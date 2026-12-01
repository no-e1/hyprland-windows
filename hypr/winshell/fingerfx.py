"""The lock screen's fingerprint, way over the top (lockscreen.py).

A glowing fingerprint drawn line by line instead of an icon, with a sci-fi
scanner around it:

  idle     a laser sweeps up and down the print and lights up the ridges
           it passes; HUD rings turn (dashes, a tick scale, a radar sweep),
           corner brackets breathe, particles orbit with trails
  touch    finger on the reader (fprintd's finger-present): everything
           spins up, a progress ring runs round
  fail     red: the print glitches (slices torn sideways, RGB split),
           shakes, a red shockwave goes out and the particles scatter
  match    the ridges light up green from the core outwards, the rings
           collapse into the middle – then a flash, shockwaves across the
           whole screen, a burst of sparks, and the print turns into a check

The print and the rings are drawn with cairo in a square around the widget
(it draws beyond its own size, nothing above clips it); the shockwaves and
the flash, which cover the whole screen, are GSK nodes (cheap on the GPU).
"""
import colorsys
import math
import random

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk  # noqa: E402

TAU = 2 * math.pi


def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def ease_out(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def ease_in(x):
    x = clamp(x)
    return x * x * x


def mix(c1, c2, k):
    return tuple(a + (b - a) * k for a, b in zip(c1, c2))


_RGBA = {}


def rgba(c, a):
    """Gdk.RGBA, kept (rounded to 1/128): making thousands per frame was
    the biggest cost of the whole layer."""
    key = (int(c[0] * 128), int(c[1] * 128), int(c[2] * 128), int(clamp(a) * 128))
    col = _RGBA.get(key)
    if col is None:
        if len(_RGBA) > 60000:
            _RGBA.clear()
        col = Gdk.RGBA()
        col.red, col.green, col.blue, col.alpha = key[0] / 128, key[1] / 128, key[2] / 128, key[3] / 128
        _RGBA[key] = col
    return col


class FingerprintFX(Gtk.Widget):
    IDLE = (0.30, 0.76, 1.00)       # Windows accent blue (#4cc2ff)
    HOT = (0.88, 0.98, 1.00)        # what the laser lights up
    OK = (0.25, 1.00, 0.56)
    FAIL = (1.00, 0.24, 0.36)
    FAIL_S = 1.15                   # s: the whole "not recognized" show
    BOOM = 0.52                     # s into the match: flash, shockwaves, sparks
    MATCH_UNLOCK_MS = 1750          # lockscreen.py unlocks then (it warps away)

    def __init__(self, size):
        super().__init__()
        self.size = size
        self.set_size_request(size, size)
        self.set_can_target(False)
        self.state, self.t0 = "idle", 0.0
        self.touch, self.touch_k = False, 0.0
        self.spin = 0.0                     # ring angle, sped up by touch / match
        self.last = None
        rnd = random.Random(11)
        self.ridges = self.make_ridges(rnd)
        # orbiting particles: (radius, speed, phase, size, tilt)
        self.orbits = [(rnd.uniform(1.2, 1.85), rnd.uniform(0.35, 1.1) * rnd.choice((-1, 1)),
                        rnd.uniform(0, TAU), rnd.uniform(0.6, 1.3), rnd.uniform(-0.6, 0.6))
                       for _ in range(40)]
        self.sparks = []
        self.glitch = []
        self.add_tick_callback(self.on_tick)

    # ── the print ──
    @staticmethod
    def make_ridges(rnd):
        """Ridges as polylines in units of the print's radius (core near the
        middle, loops on top, arches running down the sides, broken here and
        there like a real one)."""
        cx, cy = 0.0, 0.10
        ridges = []
        for k in range(10):
            r = 0.09 + k * 0.094
            start = math.radians(-70 + k * 4) if k < 4 else math.radians(-38 + k * 1.5)
            end = math.radians(250 - k * 4) if k < 4 else math.radians(218 - k * 1.5)
            seg, skip = [], 0
            steps = max(14, int((end - start) * r * 34))
            for i in range(steps + 1):
                a = start + (end - start) * i / steps
                wob = 1 + 0.045 * math.sin(a * 3 + k * 1.7)
                x = cx + r * 1.0 * wob * math.cos(a)
                y = cy - r * 1.28 * wob * math.sin(a)
                if a < 0 or a > math.pi:            # the sides run on downwards
                    y += (abs(math.sin(a)) ** 1.3) * 0.22 * r
                inside = (x / 0.86) ** 2 + ((y - 0.06) / 1.02) ** 2 <= 1
                if skip > 0 or not inside:
                    skip -= 1
                    if len(seg) > 2:
                        ridges.append(seg)
                    seg = []
                    continue
                seg.append((x, y))
                if k > 1 and rnd.random() < 0.028:  # a break in the ridge
                    skip = rnd.randint(1, 3)
            if len(seg) > 2:
                ridges.append(seg)
        return ridges

    def ridge_path(self, cr, cx, cy, R):
        for seg in self.ridges:
            cr.move_to(cx + seg[0][0] * R, cy + seg[0][1] * R)
            for x, y in seg[1:]:
                cr.line_to(cx + x * R, cy + y * R)

    def device_scale(self):
        try:
            return self.get_native().get_surface().get_scale()
        except (AttributeError, TypeError):
            return float(self.get_scale_factor() or 1)

    def ridge_masks(self, R, u):
        """The ridges drawn once (a wide glow and the thin line) as alpha
        masks: stroking ~550 points twice per frame took most of the time;
        each frame now only paints a colour through these."""
        sc = self.device_scale()
        key = (round(R, 2), round(u, 3), sc)
        if getattr(self, "_mask_key", None) != key:
            e = R * 1.35
            n = int(math.ceil(2 * e * sc)) + 2
            masks = []
            for width in (5.5 * u, 2.0 * u):
                m = cairo.ImageSurface(cairo.FORMAT_A8, n, n)
                m.set_device_scale(sc, sc)
                c = cairo.Context(m)
                c.set_line_cap(cairo.LINE_CAP_ROUND)
                c.set_line_join(cairo.LINE_JOIN_ROUND)
                self.ridge_path(c, e, e, R)
                c.set_line_width(width)
                c.stroke()
                m.flush()
                masks.append(m)
            self._masks, self._mask_e, self._mask_key = masks, e, key
        return self._masks, self._mask_e

    def paint_ridges(self, cr, cx, cy, R, u, which, dx=0.0):
        masks, e = self.ridge_masks(R, u)
        cr.mask_surface(masks[which], cx - e + dx, cy - e)

    # ── states (lockscreen.py) ──
    def set_state(self, state):
        self.state, self.t0 = state, self.now()
        if state == "fail":
            rnd = random.Random()
            self.glitch = [(rnd.uniform(-1, 1), rnd.uniform(0.05, 0.22)) for _ in range(9)]
        self.sparks = []

    def set_touch(self, on):
        self.touch = bool(on)

    @staticmethod
    def now():
        return GLib.get_monotonic_time() / 1e6

    def on_tick(self, _w, _clock):
        self.queue_draw()
        return True

    # ── drawing ──
    def do_snapshot(self, snap):
        now = self.now()
        dt = 0.016 if self.last is None else clamp(now - self.last, 0, 0.1)
        self.last = now
        t = now - self.t0
        if self.state == "fail" and t > self.FAIL_S:
            self.state = "idle"
        w, h = self.get_width(), self.get_height()
        cx, cy = w / 2, h / 2
        R = self.size * 0.42
        u = self.size / 72                   # line widths grow with the size

        self.touch_k += ((1.0 if self.touch else 0.0) - self.touch_k) * clamp(dt * 6)
        speed = 1 + 3 * self.touch_k
        if self.state == "match":
            speed = 1 + 14 * ease_in(t / self.BOOM)
        self.spin += dt * speed

        # how far the cairo drawing reaches
        ext = R * 2.3
        if self.state == "fail":
            ext = R * 5.5
        elif self.state == "match":
            ext = R * 10
        rect = Graphene.Rect().init(cx - ext, cy - ext, 2 * ext, 2 * ext)
        cr = snap.append_cairo(rect)
        cr.set_operator(cairo.OPERATOR_ADD)          # light adds up: neon
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        if self.state == "match":
            self.draw_match(cr, snap, cx, cy, R, u, t, dt)
        elif self.state == "fail":
            self.draw_fail(cr, cx, cy, R, u, t)
        else:
            self.draw_idle(cr, cx, cy, R, u, now, self.IDLE, 1.0)

    # idle (also the base of fail)
    def draw_idle(self, cr, cx, cy, R, u, now, col, alpha, ring_scale=1.0, shake=0.0, glitch=0.0):
        breath = 0.5 + 0.5 * math.sin(now * TAU / 2.6)
        cx += shake

        # soft glow behind it all
        g = cairo.RadialGradient(cx, cy, 0, cx, cy, R * 2.1)
        g.add_color_stop_rgba(0, *col, (0.16 + 0.10 * breath + 0.12 * self.touch_k) * alpha)
        g.add_color_stop_rgba(0.5, *col, 0.05 * alpha)
        g.add_color_stop_rgba(1, *col, 0)
        cr.set_source(g)
        cr.arc(cx, cy, R * 2.1, 0, TAU)
        cr.fill()

        self.draw_rings(cr, cx, cy, R * ring_scale, u, now, col, alpha)
        self.draw_brackets(cr, cx, cy, R * ring_scale, u, breath, col, alpha)

        # the laser: ping-pong over the print, a bit faster with a finger on it
        period = 2.4 / (1 + 0.8 * self.touch_k)
        ph = (now % period) / period
        s = -math.cos(ph * TAU)                      # -1 … 1, slow at the ends
        sy = cy + s * R * 1.08
        going_down = ph < 0.5

        # ridges: dim, bright where the laser is (vertical gradient)
        top, bot = cy - R * 1.2, cy + R * 1.2
        band = 0.16 * R
        def ridge_source(a_base, a_hot):
            lg = cairo.LinearGradient(0, top, 0, bot)
            pos = (sy - top) / (bot - top)
            k = band / (bot - top)
            trail = -1 if going_down else 1          # the glow lingers behind the laser
            stops = sorted({0.0, 1.0, clamp(pos - k), clamp(pos + k),
                            clamp(pos + trail * 4 * k), clamp(pos)})
            for p in stops:
                d = (p - pos) / k
                if d * trail > 0:                    # behind: long fade
                    v = math.exp(-abs(d) / 2.2)
                else:
                    v = math.exp(-d * d * 1.6)
                c = mix(col, self.HOT, v)
                lg.add_color_stop_rgba(p, *c, (a_base + (a_hot - a_base) * v) * alpha)
            return lg

        def stroke_ridges(dx=0.0, tint=None, a_mul=1.0):
            for which, ab, ah in ((0, 0.06, 0.22), (1, 0.38, 1.0)):
                if tint:
                    cr.set_source_rgba(*tint, (ab + ah) * 0.4 * a_mul * alpha)
                else:
                    cr.set_source(ridge_source(ab * a_mul, ah * a_mul))
                self.paint_ridges(cr, cx, cy, R, u, which, dx)

        if glitch > 0:
            # torn slices and an RGB split
            n = len(self.glitch)
            for i, (off, jitter) in enumerate(self.glitch):
                y0 = cy - R * 1.25 + 2.5 * R * i / n
                cr.save()
                cr.rectangle(cx - R * 2, y0, R * 4, 2.5 * R / n + 0.5)
                cr.clip()
                j = random.uniform(-1, 1) * jitter
                stroke_ridges(dx=(off + j) * R * 0.32 * glitch)
                cr.restore()
            stroke_ridges(dx=+3.5 * u * glitch, tint=(1, 0.1, 0.2), a_mul=0.6 * glitch)
            stroke_ridges(dx=-3.5 * u * glitch, tint=(0.1, 0.9, 1), a_mul=0.6 * glitch)
        else:
            stroke_ridges()

        # the laser line itself
        half = R * 1.25
        lg = cairo.LinearGradient(cx - half, 0, cx + half, 0)
        for p, a in ((0, 0), (0.15, 0.7), (0.5, 1), (0.85, 0.7), (1, 0)):
            lg.add_color_stop_rgba(p, *self.HOT, a * alpha)
        cr.set_source(lg)
        cr.rectangle(cx - half, sy - 0.75 * u, 2 * half, 1.5 * u)
        cr.fill()
        # its glow band, longer behind it
        tr = R * 0.28
        g2 = cairo.LinearGradient(0, sy - tr, 0, sy + tr)
        a_up, a_dn = (0.22, 0.04) if going_down else (0.04, 0.22)
        g2.add_color_stop_rgba(0, *col, 0)
        g2.add_color_stop_rgba(0.5 - 0.02, *col, a_up * alpha)
        g2.add_color_stop_rgba(0.5, *self.HOT, 0.35 * alpha)
        g2.add_color_stop_rgba(0.5 + 0.02, *col, a_dn * alpha)
        g2.add_color_stop_rgba(1, *col, 0)
        cr.set_source(g2)
        cr.rectangle(cx - half * 0.9, sy - tr, 1.8 * half, 2 * tr)
        cr.fill()
        # sparks where the laser leaves the print
        for side in (-1, 1):
            x = cx + side * R * 0.95
            sg = cairo.RadialGradient(x, sy, 0, x, sy, 7 * u)
            sg.add_color_stop_rgba(0, *self.HOT, 0.9 * alpha)
            sg.add_color_stop_rgba(1, *col, 0)
            cr.set_source(sg)
            cr.arc(x, sy, 7 * u, 0, TAU)
            cr.fill()

        self.draw_orbits(cr, cx, cy, R * ring_scale, u, now, col, alpha)

        # finger on the reader: a progress ring runs round
        if self.touch_k > 0.01:
            p = (now * 0.9) % 1.0
            cr.set_line_width(3 * u)
            a0 = -math.pi / 2
            for i in range(8):                        # tail fading out
                f = i / 8
                cr.set_source_rgba(*self.HOT, (1 - f) * 0.8 * self.touch_k * alpha)
                e = a0 + p * TAU * (1 - f * 0.35)
                cr.arc(cx, cy, R * 1.25 * ring_scale, e - 0.2, e)
                cr.stroke()

    def draw_rings(self, cr, cx, cy, R, u, now, col, alpha):
        sp = self.spin
        # A: three dashes
        cr.set_line_width(2.2 * u)
        cr.set_source_rgba(*col, 0.55 * alpha)
        for i in range(3):
            a = sp * 0.9 + i * TAU / 3
            cr.arc(cx, cy, R * 1.25, a, a + math.radians(68))
            cr.stroke()
        # B: tick scale, the other way round (long and short ticks: one stroke each)
        r = R * 1.43
        for long_ in (False, True):
            l = (0.09 if long_ else 0.045) * R
            for i in range(0 if long_ else 1, 72, 6 if long_ else 1):
                if not long_ and i % 6 == 0:
                    continue
                a = -sp * 0.35 + i * TAU / 72
                c, s_ = math.cos(a), math.sin(a)
                cr.move_to(cx + c * r, cy + s_ * r)
                cr.line_to(cx + c * (r + l), cy + s_ * (r + l))
            cr.set_line_width((1.6 if long_ else 1.0) * u)
            cr.set_source_rgba(*col, (0.55 if long_ else 0.25) * alpha)
            cr.stroke()
        # C: radar sweep with a fading tail
        r = R * 1.62
        head = sp * 1.7
        cr.set_line_width(2.6 * u)
        n = 12
        step = math.radians(110) / n
        for i in range(n):
            f = i / n
            cr.set_source_rgba(*mix(col, self.HOT, 1 - f), (1 - f) ** 2 * 0.85 * alpha)
            a = head - f * math.radians(110)
            cr.arc(cx, cy, r, a - step - 0.01, a)
            cr.stroke()
        # thin full circle under the sweep
        cr.set_line_width(0.8 * u)
        cr.set_source_rgba(*col, 0.16 * alpha)
        cr.arc(cx, cy, r, 0, TAU)
        cr.stroke()
        # D: little diamonds riding ring A
        for i in range(4):
            a = -sp * 1.3 + i * TAU / 4
            x, y = cx + math.cos(a) * R * 1.12, cy + math.sin(a) * R * 1.12
            d = 2.6 * u
            cr.set_source_rgba(*self.HOT, 0.75 * alpha)
            cr.move_to(x, y - d); cr.line_to(x + d, y); cr.line_to(x, y + d); cr.line_to(x - d, y)
            cr.close_path()
            cr.fill()

    def draw_brackets(self, cr, cx, cy, R, u, breath, col, alpha):
        o = R * (1.0 + 0.06 * breath + 0.05 * self.touch_k)
        l = R * 0.28
        cr.set_line_width(2.4 * u)
        cr.set_source_rgba(*mix(col, self.HOT, 0.4), (0.55 + 0.35 * breath) * alpha)
        for sx in (-1, 1):
            for sy in (-1, 1):
                x, y = cx + sx * o, cy + sy * o * 1.12
                cr.move_to(x - sx * l, y)
                cr.line_to(x, y)
                cr.line_to(x, y - sy * l)
                cr.stroke()

    def draw_orbits(self, cr, cx, cy, R, u, now, col, alpha, scatter=0.0):
        for rad, spd, ph, sz, tilt in self.orbits:
            ca, sa = math.cos(tilt), math.sin(tilt)
            rr = R * rad * (1 + scatter)
            for j in range(5):                       # the trail
                a = ph + (now - j * 0.05) * spd * (1 + 2 * self.touch_k)
                ex, ey = math.cos(a) * rr, math.sin(a) * rr * 0.42
                x, y = cx + ex * ca - ey * sa, cy + ex * sa + ey * ca
                depth = 0.55 + 0.45 * math.sin(a)       # in front: brighter
                f = 1 - j / 5
                cr.set_source_rgba(*mix(col, self.HOT, f), f * f * depth * 0.9 * alpha)
                cr.arc(x, y, max(0.4, sz * 2.2 * u * f), 0, TAU)
                cr.fill()

    # not recognized
    def draw_fail(self, cr, cx, cy, R, u, t):
        now = self.now()
        red = 1 - ease_in((t - 0.65) / (self.FAIL_S - 0.65))     # red, then back to blue
        col = mix(self.IDLE, self.FAIL, red)
        shake = math.sin(t * 55) * 9 * u * clamp(1 - t / 0.55)
        glitch = clamp(1 - t / 0.75) ** 1.5
        scatter = 0.9 * math.sin(clamp(t / 0.9) * math.pi)
        self.draw_idle(cr, cx, cy, R, u, now, col, 1.0, shake=shake, glitch=glitch)
        self.draw_orbits(cr, cx, cy, R, u, now, self.FAIL, 0.8 * red, scatter=scatter)
        # red shockwave
        for delay, width in ((0.0, 5), (0.09, 2.5)):
            p = clamp((t - delay) / 0.7)
            if 0 < p < 1:
                r = R * (1.1 + ease_out(p) * 4.2)
                cr.set_line_width(width * u * (1 - p) + 0.5)
                cr.set_source_rgba(*self.FAIL, (1 - p) ** 1.5)
                cr.arc(cx, cy, r, 0, TAU)
                cr.stroke()
        # a red X flashes in the middle
        x_a = clamp(1 - t / 0.6) * clamp(t / 0.06)
        if x_a > 0:
            d = R * 0.32
            cr.set_line_width(4 * u)
            cr.set_source_rgba(1, 0.5, 0.55, x_a)
            for s in (-1, 1):
                cr.move_to(cx - d, cy - s * d)
                cr.line_to(cx + d, cy + s * d)
            cr.stroke()

    # recognized
    def draw_match(self, cr, snap, cx, cy, R, u, t, dt):
        now = self.now()
        B = self.BOOM
        pre = clamp(t / B)
        col = mix(self.IDLE, self.OK, ease_out(pre * 1.6))
        ring_scale = 1 - 0.9 * ease_in((t - 0.22) / (B - 0.22))
        fade_print = 1 - ease_out((t - B) / 0.25)

        # glow, building up to the boom
        g = cairo.RadialGradient(cx, cy, 0, cx, cy, R * 2.4)
        g.add_color_stop_rgba(0, *self.OK, 0.25 + 0.5 * pre)
        g.add_color_stop_rgba(0.45, *self.OK, 0.08 + 0.12 * pre)
        g.add_color_stop_rgba(1, *self.OK, 0)
        cr.set_source(g)
        cr.arc(cx, cy, R * 2.4, 0, TAU)
        cr.fill()

        if t < B:
            self.draw_rings(cr, cx, cy, R * ring_scale, u, now, col, 1.0)
            self.draw_orbits(cr, cx, cy, R * ring_scale, u, now, col, 1.0)

        # the ridges light up from the core outwards
        if fade_print > 0:
            p = ease_out(t / (B * 0.9))
            core_y = cy + 0.10 * R
            for which, a in ((0, 0.25), (1, 1.0)):
                rg = cairo.RadialGradient(cx, core_y, 0, cx, core_y, R * 1.35)
                edge = clamp(p)
                rg.add_color_stop_rgba(0, *mix(self.OK, (1, 1, 1), 0.5), a * fade_print)
                rg.add_color_stop_rgba(max(0.001, edge * 0.92), *self.OK, a * fade_print)
                rg.add_color_stop_rgba(min(1, edge + 0.04), *self.IDLE, a * 0.35 * fade_print)
                rg.add_color_stop_rgba(1, *self.IDLE, a * 0.35 * fade_print)
                cr.set_source(rg)
                self.paint_ridges(cr, cx, cy, R, u, which)

        if t < B:
            return

        tb = t - B
        # sparks: spawned once at the boom
        if not self.sparks:
            rnd = random.Random()
            for _ in range(260):
                a = rnd.uniform(0, TAU)
                v = rnd.uniform(2.5, 11) * R
                self.sparks.append([cx, cy, math.cos(a) * v, math.sin(a) * v,
                                    rnd.uniform(0.45, 1.0), rnd.uniform(0.8, 2.2)])
        for s in self.sparks:
            if tb > s[4]:
                continue
            drag = math.exp(-3.2 * dt)
            s[2] *= drag
            s[3] = s[3] * drag + R * 2.2 * dt        # a little gravity
            x0, y0 = s[0], s[1]
            s[0] += s[2] * dt
            s[1] += s[3] * dt
            life = 1 - tb / s[4]
            cr.set_line_width(s[5] * u * (0.5 + life))
            c = mix(self.OK, (1, 1, 1), life ** 2)
            cr.set_source_rgba(*c, life)
            cr.move_to(x0 - s[2] * 0.03, y0 - s[3] * 0.03)
            cr.line_to(s[0], s[1])
            cr.stroke()

        # the check draws itself, pops and glows
        pc = ease_out(tb / 0.28)
        pop = 1 + 0.25 * math.sin(clamp(tb / 0.35) * math.pi)
        pts = [(-0.42, 0.02), (-0.12, 0.33), (0.46, -0.30)]
        pts = [(cx + x * R * pop, cy + y * R * pop) for x, y in pts]
        l1 = math.dist(pts[0], pts[1])
        l2 = math.dist(pts[1], pts[2])
        L = (l1 + l2) * pc
        for width, a in ((14 * u, 0.18), (7 * u, 0.35), (3.4 * u, 1.0)):
            cr.move_to(*pts[0])
            if L <= l1:
                f = L / l1
                cr.line_to(pts[0][0] + (pts[1][0] - pts[0][0]) * f, pts[0][1] + (pts[1][1] - pts[0][1]) * f)
            else:
                cr.line_to(*pts[1])
                f = (L - l1) / l2
                cr.line_to(pts[1][0] + (pts[2][0] - pts[1][0]) * f, pts[1][1] + (pts[2][1] - pts[1][1]) * f)
            cr.set_source_rgba(*mix(self.OK, (1, 1, 1), 0.35), a)
            cr.set_line_width(width)
            cr.stroke()
        # a ring settles around the check
        cr.set_line_width(2.4 * u)
        cr.set_source_rgba(*self.OK, 0.9 * ease_out(tb / 0.3))
        cr.arc(cx, cy, R * (1.1 + 0.4 * (1 - ease_out(tb / 0.4))), 0, TAU)
        cr.stroke()

        # flash over the whole screen
        fl = 0.55 * (1 - ease_out(tb / 0.4))
        if fl > 0.005:
            big = Graphene.Rect().init(-6000, -6000, 12000, 12000)
            snap.append_color(rgba(mix(self.OK, (1, 1, 1), 0.7), fl), big)
        # shockwaves across the whole screen (GSK: borders with a glow)
        for delay, width, a in ((0.0, 9, 1.0), (0.05, 5, 0.85), (0.11, 3, 0.7), (0.18, 2, 0.6),
                                (0.28, 1.6, 0.5), (0.4, 1.2, 0.4)):
            p = (tb - delay) / 0.75
            if not 0 < p < 1:
                continue
            r = R * 1.2 + ease_out(p) * 2600
            box = Graphene.Rect().init(cx - r, cy - r, 2 * r, 2 * r)
            rr = Gsk.RoundedRect()
            rr.init_from_rect(box, r)
            c = rgba(mix(self.OK, (1, 1, 1), 0.3), a * (1 - p) ** 1.4)
            glow = rgba(self.OK, a * 0.6 * (1 - p) ** 1.4)
            snap.append_outset_shadow(rr, glow, 0, 0, 0, 26)
            snap.append_inset_shadow(rr, glow, 0, 0, 0, 26)
            bw = max(1.0, width * u * (1 - p * 0.6))
            snap.append_border(rr, [bw] * 4, [c] * 4)


# ── the whole lock screen ─────────────────────────────────────────────────
def stops(*pairs):
    out = []
    for off, col in pairs:
        s = Gsk.ColorStop()
        s.offset, s.color = off, col
        out.append(s)
    return out


def R_(x, y, w, h):
    return Graphene.Rect().init(x, y, w, h)


def P_(x, y):
    return Graphene.Point().init(x, y)


class LockFX(Gtk.Widget):
    """A full-screen layer between the background and the clock / sign-in,
    all GSK nodes (no full-screen cairo):

      a synthwave grid floor rushing towards you, a plexus of drifting
      points linked by lines, energy waves rolling out of the fingerprint,
      CRT scanlines with a rolling band, a neon glow round the edges and HUD
      read-outs in the corners (status, a hex dump, a bar graph, the time to
      the millisecond)

    It follows the fingerprint (FingerprintFX) – finger on the reader: the
    points are pulled into it, the grid speeds up; not recognized: red
    flash, the screen tears, ACCESS DENIED; recognized: ACCESS GRANTED,
    hyperspace streaks and the points blown away."""
    MAG = (1.00, 0.22, 0.82)            # synthwave magenta for the grid
    MONO = "JetBrains Mono, DejaVu Sans Mono, monospace"

    def __init__(self, anchor, name=""):
        super().__init__()
        self.set_can_target(False)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.anchor = anchor            # () -> the FingerprintFX in front, or None
        self.name = name.upper()
        self.state, self.t0 = "idle", 0.0
        self.touch, self.touch_k = False, 0.0
        self.scroll = 0.0
        self.last = None
        rnd = random.Random(5)
        self.nodes = [[rnd.random(), rnd.random(), rnd.uniform(-1, 1) * 0.014,
                       rnd.uniform(-1, 1) * 0.014, rnd.uniform(0.7, 1.8)] for _ in range(130)]
        self.hex = [self.hex_line(rnd) for _ in range(9)]
        self.hex_t = 0.0
        self.bars = [rnd.random() for _ in range(28)]
        self.bar_goal = list(self.bars)
        self.tears, self.tears_t = [], 0.0
        self.streaks = []
        self.bolts = []                 # [points, until, colour, width]
        self.next_bolt = 0.0
        # typing the password ("power mode"): bursts, rings, bolts, a combo
        self.entry = self.avatar = None
        self.bursts, self.rings, self.zaps = [], [], []
        self.combo, self.combo_t, self.combo_pop = 0, 0.0, 0.0
        self.hue = 0.55
        self.charge_t = None
        self.layouts = {}
        self.add_tick_callback(lambda *_: (getattr(self, "revealed", False) and self.queue_draw(), True)[1])

    # ── the password ──
    GLYPHS = list("✦◆▲✚⬢※ЖΨΩΣλ#$%&01アカサナムヲ⚡★♦")
    TIERS = ((40, "UNSTOPPABLE"), (30, "GODLIKE"), (20, "RAMPAGE"), (12, "MEGA COMBO"),
             (6, "COMBO"), (2, ""))

    def bind(self, entry=None, avatar=None, active=None):
        self.entry, self.avatar = entry, avatar
        self.active = active or (lambda: True)   # the sign-in is up

    def center_of(self, wdg, fx=0.5, fy=0.5):
        if wdg is None or not wdg.get_mapped():
            return None
        ok, pt = wdg.compute_point(self, P_(wdg.get_width() * fx, wdg.get_height() * fy))
        return (pt.x, pt.y) if ok else None

    def key_col(self):
        r, g, b = colorsys.hsv_to_rgb(self.hue % 1.0, 0.75, 1.0)
        return (r, g, b)

    def key(self, kind, n=0):
        """A key in the password field: "type" (n = length now), "delete",
        "submit". Never the characters themselves – only that one came."""
        now = FingerprintFX.now()
        w = max(1, self.get_width())
        pos = None
        if self.entry is not None and self.entry.get_mapped():
            ew = self.entry.get_width()
            pos = self.center_of(self.entry, clamp((14 + n * 9) / max(ew, 1), 0.05, 0.85), 0.5)
        if pos is None:
            pos = (w / 2, self.get_height() * 0.62)
        x, y = pos
        rnd = random.Random()
        if kind == "type":
            self.combo = self.combo + 1 if now - self.combo_t < 1.1 else 1
            self.combo_t, self.combo_pop = now, now
            self.hue += 0.083
            power = min(1.0, self.combo / 25)
            col = self.key_col()
            count = int(14 + 40 * power)
            self.bursts.append([now, [(x, y, rnd.uniform(0, TAU), rnd.uniform(120, 420 + 700 * power),
                                       rnd.uniform(0.35, 0.8), rnd.choice(self.GLYPHS), rnd.uniform(9, 16 + 14 * power),
                                       rnd.uniform(-300, 300)) for _ in range(count)], col])
            self.rings.append([now, x, y, col, 0.45 + 0.4 * power, 60 + 260 * power])
            src = self.center_of(self.avatar) or (w / 2, y - 300)
            self.zaps.append([src, (x, y), now + 0.09 + 0.08 * power, col, 1.2 + 2.2 * power])
            if self.combo >= 12 and self.combo % 4 == 0:        # big combos: bolts to the edges
                for _ in range(2 + self.combo // 10):
                    a = rnd.uniform(0, TAU)
                    self.zaps.append([(x, y), (x + math.cos(a) * 2400, y + math.sin(a) * 2400),
                                      now + 0.18, col, 2.4])
        elif kind == "delete":
            self.combo = max(0, self.combo - 3)
            col = FingerprintFX.FAIL
            self.bursts.append([now, [(x, y, rnd.uniform(0, TAU), rnd.uniform(60, 260), rnd.uniform(0.25, 0.5),
                                       rnd.choice("✖✕╳/\\"), rnd.uniform(10, 16), rnd.uniform(-200, 200))
                                      for _ in range(12)], col])
            self.rings.append([now, x, y, col, 0.3, 90])
            self.tears_t = now
            self.tears = [(y + rnd.uniform(-24, 24), rnd.uniform(2, 10), rnd.uniform(-60, 60),
                           rnd.choice((col, (0.1, 0.9, 1))), rnd.uniform(0.2, 0.5)) for _ in range(8)]
            self.del_t = now
        elif kind == "submit":
            self.charge_t = now
            self.charge_at = (x, y)
            col = self.key_col()
            for i in range(3):
                self.rings.append([now + i * 0.06, x, y, col, 0.6, 500])

    def draw_typing(self, snap, now, w, h, col, small):
        # flying glyphs
        keep = []
        for t0, parts, c in self.bursts:
            tb = now - t0
            alive = False
            for x, y, a, v, life, g, sz, spin in parts:
                if tb > life:
                    continue
                alive = True
                k = 1 - tb / life
                d = v * (1 - math.exp(-3.2 * tb)) / 3.2
                px, py = x + math.cos(a) * d, y + math.sin(a) * d + 160 * tb * tb
                lay = self.text(("g", g, int(sz)), g, f"{self.MONO} Bold {int(sz)}")
                lw, lh = lay.get_pixel_size()
                snap.save()
                snap.translate(P_(px, py))
                snap.rotate(spin * tb)
                snap.translate(P_(-lw / 2, -lh / 2))
                snap.append_layout(lay, rgba(mix(c, (1, 1, 1), k * 0.6), k))
                snap.restore()
            if alive:
                keep.append((t0, parts, c))
        self.bursts = keep[-40:]
        # rings
        keep = []
        for t0, x, y, c, life, size in self.rings:
            tb = now - t0
            if tb < 0:
                keep.append((t0, x, y, c, life, size))
                continue
            if tb > life:
                continue
            p = tb / life
            r = 8 + ease_out(p) * size
            rr = Gsk.RoundedRect()
            rr.init_from_rect(R_(x - r, y - r, 2 * r, 2 * r), r)
            snap.append_border(rr, [max(1, 4 * (1 - p))] * 4, [rgba(c, (1 - p) * 0.9)] * 4)
            snap.append_outset_shadow(rr, rgba(c, (1 - p) * 0.5), 0, 0, 0, 16)
            keep.append((t0, x, y, c, life, size))
        self.rings = keep[-30:]
        # zaps
        self.zaps = [z for z in self.zaps if z[2] > now]
        for (x1, y1), (x2, y2), until, c, wd in self.zaps:
            self.draw_bolt(snap, self.bolt_points(x1, y1, x2, y2, 0.18, 5), c, wd, random.uniform(0.6, 1))
        # delete: red tears over the field
        if now - getattr(self, "del_t", -9) < 0.25 and not (self.state == "fail"):
            k = 1 - (now - self.del_t) / 0.25
            for y, th, dx, c, a in self.tears:
                snap.append_color(rgba(c, a * k), R_(dx + w * 0.3, y, w * 0.4, th))
        # submit: particles pour in from the edges
        if self.charge_t is not None:
            tc = now - self.charge_t
            if tc > 1.6 or self.state in ("match", "fail") and tc > 0.5:
                self.charge_t = None
            else:
                x, y = self.charge_at
                rnd = random.Random(int(self.charge_t * 1000))
                c = self.key_col()
                for i in range(140):
                    a = rnd.uniform(0, TAU)
                    sp = rnd.uniform(0.6, 1.4)
                    f = (tc * sp * 1.6 + rnd.random()) % 1.0
                    d = (1 - f) ** 2 * math.hypot(w, h) * 0.7
                    x2, y2 = x + math.cos(a) * d, y + math.sin(a) * d
                    x1, y1 = x + math.cos(a) * (d + 40 + 120 * (1 - f)), y + math.sin(a) * (d + 40 + 120 * (1 - f))
                    self.line(snap, x1, y1, x2, y2, rgba(c, 0), 1.6, col2=rgba(mix(c, (1, 1, 1), 0.5), 0.9 * f))
                glow = Gsk.RoundedRect()
                r = 30 + 60 * clamp(tc / 0.6)
                glow.init_from_rect(R_(x - r, y - r, 2 * r, 2 * r), r)
                snap.append_outset_shadow(glow, rgba(c, 0.6), 0, 0, 0, 40)
        # the combo
        if self.combo >= 2 and now - self.combo_t < 1.6:
            fade = 1 - ease_in((now - self.combo_t - 1.1) / 0.5)
            word = next((wd for lim, wd in self.TIERS if self.combo >= lim), "")
            pop = 1 + 0.6 * (1 - ease_out((now - self.combo_pop) / 0.25)) * min(1, 0.3 + self.combo / 20)
            ex = self.center_of(self.entry, 1.0, 0.5) if self.entry is not None else None
            bx, by = (ex[0] + 40, ex[1] - 40) if ex else (w * 0.66, h * 0.6)
            c = self.key_col()
            shake = random.uniform(-1, 1) * min(8, self.combo * 0.3)
            snap.save()
            snap.translate(P_(bx + shake, by + shake))
            snap.rotate(-8 + shake)
            snap.scale(pop, pop)
            self.put_text(snap, "combo", f"×{self.combo}", f"{self.MONO} Bold {int(30 + min(40, self.combo * 1.4))}",
                          0, 0, c, fade, split=2 + min(10, self.combo * 0.4))
            if word:
                self.put_text(snap, "comboword", word, f"{self.MONO} Bold 15", 4, -22, mix(c, (1, 1, 1), 0.4),
                              fade, split=1.5)
            snap.restore()

    def draw_avatar_hud(self, cr_snap, now, col):
        """Lock-on rings round the profile picture."""
        snap = cr_snap
        c = self.center_of(self.avatar)
        if c is None:
            return
        x, y = c
        r0 = self.avatar.get_width() / 2
        ext = r0 * 1.9
        cr = snap.append_cairo(R_(x - ext, y - ext, 2 * ext, 2 * ext))
        cr.set_operator(cairo.OPERATOR_ADD)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        boost = 1 + min(3, self.combo * 0.15) if now - self.combo_t < 1.2 else 1
        sp = now * boost
        k = self.key_col() if now - self.combo_t < 1.2 else col
        cr.set_line_width(3)
        for i in range(4):
            a = sp * 1.1 + i * TAU / 4
            cr.set_source_rgba(*k, 0.8)
            cr.arc(x, y, r0 + 14, a, a + 0.9)
            cr.stroke()
        cr.set_line_width(1.2)
        for i in range(48):
            a = -sp * 0.5 + i * TAU / 48
            l = 9 if i % 4 == 0 else 4
            cr.set_source_rgba(*k, 0.55 if i % 4 == 0 else 0.25)
            cr.move_to(x + math.cos(a) * (r0 + 24), y + math.sin(a) * (r0 + 24))
            cr.line_to(x + math.cos(a) * (r0 + 24 + l), y + math.sin(a) * (r0 + 24 + l))
            cr.stroke()
        for i in range(10):
            f = i / 10
            a = sp * 2.3 - f * 1.2
            cr.set_source_rgba(*mix(k, (1, 1, 1), 1 - f), (1 - f) ** 2)
            cr.set_line_width(4)
            cr.arc(x, y, r0 + 42, a - 0.13, a)
            cr.stroke()
        o, l = r0 + 54 + 4 * math.sin(now * 3), r0 * 0.4
        cr.set_line_width(2.5)
        cr.set_source_rgba(*mix(k, (1, 1, 1), 0.4), 0.8)
        for sx in (-1, 1):
            for sy in (-1, 1):
                cr.move_to(x + sx * o - sx * l, y + sy * o)
                cr.line_to(x + sx * o, y + sy * o)
                cr.line_to(x + sx * o, y + sy * o - sy * l)
                cr.stroke()

    @staticmethod
    def hex_line(rnd):
        addr = rnd.randrange(0x10000000, 0xFFFFFFFF)
        return f"0x{addr:08X}  " + " ".join(f"{rnd.randrange(256):02X}" for _ in range(12))

    def set_state(self, state):
        self.state, self.t0 = state, FingerprintFX.now()
        self.streaks = []
        self.bolts_fired = False

    def set_touch(self, on):
        self.touch = bool(on)

    def text(self, key, text, font):
        """Pango layouts, made again only when their text changes."""
        lay = self.layouts.get(key)
        if lay is None or lay[0] != (text, font):
            from gi.repository import Pango
            l = self.create_pango_layout(text)
            l.set_font_description(Pango.FontDescription.from_string(font))
            self.layouts[key] = lay = ((text, font), l)
        return lay[1]

    def put_text(self, snap, key, text, font, x, y, col, a, center=False, split=0.0):
        lay = self.text(key, text, font)
        if center:
            x -= lay.get_pixel_size()[0] / 2
        for dx, c, k in ((split, (1, 0.1, 0.25), 0.7), (-split, (0.1, 0.9, 1), 0.7), (0, col, 1)):
            if c is not col and not split:
                continue
            snap.save()
            snap.translate(P_(x + dx, y))
            snap.append_layout(lay, rgba(c, a * k))
            snap.restore()
        return lay.get_pixel_size()

    def line(self, snap, x1, y1, x2, y2, col, width=1.0, fade=False, col2=None):
        d = math.hypot(x2 - x1, y2 - y1)
        if d < 0.5:
            return
        snap.save()
        snap.translate(P_(x1, y1))
        snap.rotate(math.degrees(math.atan2(y2 - y1, x2 - x1)))
        r = R_(0, -width / 2, d, width)
        if fade or col2 is not None:
            snap.append_linear_gradient(r, P_(0, 0), P_(d, 0),
                                        stops((0, col), (1, col2 if col2 is not None else rgba((1, 1, 1), 0))))
        else:
            snap.append_color(col, r)
        snap.restore()

    @staticmethod
    def bolt_points(x1, y1, x2, y2, rough=0.22, depth=6):
        """Lightning: midpoint displacement, a new shape every frame."""
        pts = [(x1, y1), (x2, y2)]
        off = math.hypot(x2 - x1, y2 - y1) * rough
        for _ in range(depth):
            out = [pts[0]]
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                mx, my = (ax + bx) / 2, (ay + by) / 2
                dx, dy = by - ay, ax - bx
                d = math.hypot(dx, dy) or 1
                k = random.uniform(-off, off)
                out += [(mx + dx / d * k, my + dy / d * k), (bx, by)]
            pts = out
            off /= 2
        return pts

    def draw_bolt(self, snap, pts, col, width, a):
        glow = rgba(col, a * 0.25)
        core = rgba(mix(col, (1, 1, 1), 0.75), a)
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            self.line(snap, x1, y1, x2, y2, glow, width * 4)
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            self.line(snap, x1, y1, x2, y2, core, width)

    def reveal(self):
        if not getattr(self, "revealed", False):
            self.revealed, self.reveal_t = True, FingerprintFX.now()
            self.last = None

    def do_snapshot(self, snap):
        """Nothing at all until revealed (a plain Windows lock screen), then
        it glitches in: SYSTEM OVERRIDE."""
        if not getattr(self, "revealed", False):
            return
        now = FingerprintFX.now()
        tr = now - self.reveal_t
        w, h = self.get_width(), self.get_height()
        k = ease_out(tr / 0.7)
        if k < 1:
            snap.push_opacity(k)
        self.draw_all(snap)
        if k < 1:
            snap.pop()
        if tr < 1.2 and w > 10:
            self.draw_override(snap, now, w, h, tr)

    def draw_override(self, snap, now, w, h, tr):
        if tr < 0.12:
            snap.append_color(rgba((1, 1, 1), 0.8 * (1 - tr / 0.12)), R_(0, 0, w, h))
        if tr < 0.6:
            rnd = random.Random(int(now * 30))
            for _ in range(22):
                c = rnd.choice(((1, 0.1, 0.3), (0.1, 0.9, 1), (1, 1, 1), (0.3, 0.75, 1)))
                snap.append_color(rgba(c, rnd.uniform(0.1, 0.5) * (1 - tr / 0.6)),
                                  R_(rnd.uniform(-80, 80), rnd.uniform(0, h), w, rnd.uniform(2, 40)))
        a = clamp(tr / 0.05) * (1 - ease_in((tr - 0.8) / 0.4))
        if a > 0:
            split = 4 + 14 * clamp(1 - tr / 0.5)
            jit = random.uniform(-1, 1) * 12 * clamp(1 - tr / 0.4)
            self.put_text(snap, "ovr", "⚠ SYSTEM OVERRIDE", f"{self.MONO} Bold 54", w / 2 + jit, h * 0.74,
                          (1, 1, 1), a, center=True, split=split)

    def draw_all(self, snap):
        now = FingerprintFX.now()
        dt = 0.016 if self.last is None else clamp(now - self.last, 0, 0.1)
        self.last = now
        t = now - self.t0
        w, h = self.get_width(), self.get_height()
        if w < 10 or h < 10:
            return
        self.touch_k += ((1.0 if self.touch else 0.0) - self.touch_k) * clamp(dt * 5)
        breath = 0.5 + 0.5 * math.sin(now * TAU / 2.6)

        # where the fingerprint is
        fx = self.anchor()
        cx, cy, small = w / 2, h * 0.5, False
        if fx is not None and fx.get_mapped():
            ok, pt = fx.compute_point(self, P_(fx.get_width() / 2, fx.get_height() / 2))
            if ok:
                cx, cy = pt.x, pt.y
            small = fx.size < 90

        fail = self.state == "fail" and t < 2.0
        match = self.state == "match"
        red = (1 - ease_in((t - 1.1) / 0.8)) if fail else 0.0
        green = ease_out(t / 0.45) if match else 0.0
        col = mix(mix(FingerprintFX.IDLE, FingerprintFX.HOT, 0.4 * self.touch_k), FingerprintFX.FAIL, red)
        col = mix(col, FingerprintFX.OK, green)
        grid_col = mix(self.MAG, col, 0.35 + 0.65 * max(red, green))
        boom = match and t > FingerprintFX.BOOM
        tb = t - FingerprintFX.BOOM

        # 1. neon glow round the edges
        full = Gsk.RoundedRect()
        full.init_from_rect(R_(0, 0, w, h), 0)
        edge_a = 0.30 + 0.18 * breath + 0.25 * self.touch_k + 0.5 * red + 0.6 * green
        snap.append_inset_shadow(full, rgba(col, edge_a), 0, 0, 0, 180)
        snap.append_inset_shadow(full, rgba(mix(col, (1, 1, 1), 0.3), edge_a * 0.6), 0, 0, 0, 24)

        # 1b. light rays turning out of the fingerprint
        rays_a = 0.05 + 0.05 * breath + 0.1 * self.touch_k + 0.3 * red + (0.4 * green if match else 0)
        L = math.hypot(w, h)
        snap.save()
        snap.translate(P_(cx, cy))
        snap.rotate((now * (12 + 60 * self.touch_k + (200 if match else 0))) % 360)
        for i in range(18):
            snap.save()
            snap.rotate(i * 20)
            wdt = 60 + 30 * math.sin(now * 1.3 + i)
            snap.append_linear_gradient(R_(0, -wdt / 2, L, wdt), P_(0, 0), P_(L, 0),
                                        stops((0, rgba(col, rays_a)), (1, rgba(col, 0))))
            snap.restore()
        snap.restore()

        # 2a. synthwave sun sinking into the horizon, cut into stripes
        hy0 = h * 0.66
        sr = h * 0.25
        sun = Gsk.RoundedRect()
        sun.init_from_rect(R_(w / 2 - sr, hy0 - sr * 1.25, 2 * sr, 2 * sr), sr)
        snap.push_rounded_clip(sun)
        top = hy0 - sr * 1.25
        y, band = top, 0
        sun_hot = mix((1.0, 0.85, 0.3), col, 0.5 * max(red, green))
        sun_low = mix(self.MAG, col, 0.5 * max(red, green))
        while y < hy0:
            f = (y - top) / (hy0 - top)
            gap = 0 if f < 0.45 else 2 + (f - 0.45) * 26
            hgt = max(2, 30 - (f * 22))
            hb = min(hgt, hy0 - y)
            snap.append_linear_gradient(R_(w / 2 - sr, y, 2 * sr, hb), P_(0, top), P_(0, hy0),
                                        stops((0, rgba(sun_hot, 0.75)), (1, rgba(sun_low, 0.75))))
            y += hb + gap
            band += 1
        snap.pop()
        sun_glow = Gsk.RoundedRect()
        sun_glow.init_from_rect(R_(w / 2 - sr, hy0 - sr * 1.25, 2 * sr, 2 * sr), sr)
        snap.push_clip(R_(0, 0, w, hy0))
        snap.append_outset_shadow(sun_glow, rgba(sun_low, 0.35 + 0.15 * breath), 0, 0, 10, 90)
        snap.pop()

        # 2. synthwave grid floor
        speed = 0.35 + 1.2 * self.touch_k + (5 * ease_in(t / 0.6) if match else 0) - (1.5 * red)
        self.scroll = (self.scroll + dt * speed) % 1.0
        hy = hy0
        floor_a = 0.85
        # horizon: a bright line with a glow above and below
        snap.append_linear_gradient(R_(0, hy - 60, w, 120), P_(0, hy - 60), P_(0, hy + 60),
                                    stops((0, rgba(grid_col, 0)), (0.5, rgba(grid_col, 0.28 * floor_a)),
                                          (1, rgba(grid_col, 0))))
        snap.append_linear_gradient(R_(0, hy - 1, w, 2), P_(0, 0), P_(w, 0),
                                    stops((0, rgba(grid_col, 0)), (0.5, rgba(mix(grid_col, (1, 1, 1), 0.6), floor_a)),
                                          (1, rgba(grid_col, 0))))
        n = 16
        for i in range(n):
            f = (i + self.scroll) / n
            y = hy + (h - hy) * f ** 2.3
            th = 1 + 2.2 * f
            a = (f ** 0.8) * 0.75 * floor_a
            snap.append_linear_gradient(R_(0, y - th / 2, w, th), P_(0, 0), P_(w, 0),
                                        stops((0, rgba(grid_col, 0)), (0.2, rgba(grid_col, a)),
                                              (0.8, rgba(grid_col, a)), (1, rgba(grid_col, 0))))
        for k in range(-18, 19):
            xb = w / 2 + k * w * 0.075
            self.line(snap, w / 2, hy, xb, h, rgba(grid_col, 0), 1.0 + 0.3 * abs(k) / 18,
                      col2=rgba(grid_col, 0.6 * floor_a * (1 - abs(k) / 22)))

        # 3. plexus: points drifting, linked when close
        for nd in self.nodes:
            px, py = nd[0] * w, nd[1] * h
            dxc, dyc = cx - px, cy - py
            dist = math.hypot(dxc, dyc) + 1
            if self.touch_k > 0.05 and not match:      # pulled into the fingerprint
                pull = 0.9 * self.touch_k * dt
                nd[2] += dxc / dist * pull / w * 60
                nd[3] += dyc / dist * pull / h * 60
            if boom and tb < 0.1:                       # blown away
                nd[2] -= dxc / dist * 1.4
                nd[3] -= dyc / dist * 1.4
            if fail and t < 0.1:
                nd[2] -= dxc / dist * 0.5 + random.uniform(-0.2, 0.2)
                nd[3] -= dyc / dist * 0.5 + random.uniform(-0.2, 0.2)
            if self.touch_k < 0.05 and not boom and dist < min(w, h) * 0.35:
                nd[2] -= dxc / dist * 0.05 * dt / (dist / 200 + 0.3)     # drift apart again
                nd[3] -= dyc / dist * 0.05 * dt / (dist / 200 + 0.3)
            sp = math.hypot(nd[2], nd[3])
            if sp > 0.02 and not boom:                  # settle back to a drift
                nd[2] *= math.exp(-1.6 * dt)
                nd[3] *= math.exp(-1.6 * dt)
            nd[0] = (nd[0] + nd[2] * dt) % 1.0
            nd[1] = (nd[1] + nd[3] * dt) % 1.0
        pts = [(nd[0] * w, nd[1] * h, nd[4]) for nd in self.nodes]
        D = min(w, h) * 0.15
        D2 = D * D
        covered = self.state in ("verify", "casino") or (self.state == "fail" and t < 2.9)
        if not covered:                                 # (a panel hides them anyway)
            # at most 4 links per point, 450 in all – a clump of points pulled
            # into the fingerprint made it thousands
            links = [0] * len(pts)
            drawn = 0
            for i in range(len(pts)):
                if links[i] >= 4:
                    continue
                x1, y1, _s = pts[i]
                for j in range(i + 1, len(pts)):
                    if links[j] >= 4:
                        continue
                    x2, y2, _s2 = pts[j]
                    ddx, ddy = x2 - x1, y2 - y1
                    d2 = ddx * ddx + ddy * ddy
                    if d2 < D2:
                        a = (1 - math.sqrt(d2) / D) * 0.42
                        self.line(snap, x1, y1, x2, y2, rgba(col, a), 1.0)
                        links[i] += 1
                        links[j] += 1
                        drawn += 1
                        if links[i] >= 4:
                            break
                if drawn > 450:
                    break
        for x, y, sz in pts:
            s = 2.2 * sz
            snap.append_color(rgba(mix(col, (1, 1, 1), 0.5), 0.85), R_(x - s / 2, y - s / 2, s, s))
            snap.append_color(rgba(col, 0.12), R_(x - s * 2, y - s * 2, s * 4, s * 4))

        # 3b. lightning from the fingerprint into the plexus (and the edges)
        bolt_col = mix(col, (0.75, 0.55, 1.0), 0.3 * (1 - max(red, green)))
        if now > self.next_bolt and not match:
            near = sorted(pts, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
            for x, y, _s in near[:1 + int(3 * self.touch_k) + (4 if fail and t < 0.3 else 0)]:
                if (x - cx) ** 2 + (y - cy) ** 2 < (min(w, h) * 0.6) ** 2:
                    self.bolts.append([x, y, now + random.uniform(0.08, 0.22), 1.6])
            self.next_bolt = now + (random.uniform(0.6, 1.6) / (1 + 6 * self.touch_k)) * (0.25 if fail else 1)
        if boom and not getattr(self, "bolts_fired", True):
            self.bolts_fired = True
            for i in range(16):
                a = i * TAU / 16 + random.uniform(-0.15, 0.15)
                self.bolts.append([cx + math.cos(a) * L, cy + math.sin(a) * L, now + random.uniform(0.3, 0.6), 3.0])
        self.bolts = [b for b in self.bolts if b[2] > now]
        for bx, by, until, width in self.bolts:
            flick = random.uniform(0.55, 1.0)
            self.draw_bolt(snap, self.bolt_points(cx, cy, bx, by), bolt_col, width, flick)

        # 4. energy waves out of the fingerprint
        period = 2.4 / (1 + 2 * self.touch_k)
        maxr = math.hypot(max(cx, w - cx), max(cy, h - cy))
        for off in (0.0, 0.5):
            p = ((now / period) + off) % 1.0
            r = 60 + ease_out(p) * maxr
            rr = Gsk.RoundedRect()
            rr.init_from_rect(R_(cx - r, cy - r, 2 * r, 2 * r), r)
            a = (1 - p) ** 2 * (0.35 + 0.3 * self.touch_k)
            snap.append_border(rr, [1.5] * 4, [rgba(col, a)] * 4)
            snap.append_outset_shadow(rr, rgba(col, a * 0.5), 0, 0, 0, 14)

        # 5. hyperspace streaks (recognized)
        if boom:
            if not self.streaks:
                rnd = random.Random()
                self.streaks = [[rnd.uniform(0, TAU), rnd.uniform(20, 260), rnd.uniform(900, 3400),
                                 rnd.uniform(1, 3)] for _ in range(420)]
            for st in self.streaks:
                st[2] *= math.exp(1.9 * dt)             # accelerating
                st[1] += st[2] * dt
                L = st[2] * 0.09
                a = clamp(1 - tb / 1.1)
                x2, y2 = cx + math.cos(st[0]) * st[1], cy + math.sin(st[0]) * st[1]
                x1, y1 = cx + math.cos(st[0]) * max(0, st[1] - L), cy + math.sin(st[0]) * max(0, st[1] - L)
                self.line(snap, x1, y1, x2, y2, rgba(col, 0), st[3],
                          col2=rgba(mix(col, (1, 1, 1), 0.6), a))

        # 5b. the profile picture locked on, the password power mode
        if self.avatar is not None and self.state not in ("verify", "casino") and getattr(self, "active", lambda: True)():
            self.draw_avatar_hud(snap, now, col)
        self.draw_typing(snap, now, w, h, col, small)

        # 6. scanlines and a rolling band
        snap.append_repeating_linear_gradient(R_(0, 0, w, h), P_(0, 0), P_(0, 3),
                                              stops((0, rgba((0, 0, 0), 0)), (0.5, rgba((0, 0, 0), 0)),
                                                    (0.5, rgba((0, 0, 0), 0.16)), (1, rgba((0, 0, 0), 0.16))))
        by = ((now * 0.12) % 1.3 - 0.15) * h
        snap.append_linear_gradient(R_(0, by, w, h * 0.14), P_(0, by), P_(0, by + h * 0.14),
                                    stops((0, rgba(col, 0)), (0.7, rgba(col, 0.05)),
                                          (0.72, rgba((1, 1, 1), 0.09)), (1, rgba(col, 0))))

        # 7. HUD read-outs
        self.hud(snap, w, h, now, dt, col, red, green, fail, match)

        # 7b. the fake FBI identification
        if self.state == "verify":
            self.draw_verify(snap, now, w, h)
            self.draw_verify_text(snap, now, w, h)
        if self.state == "casino":
            self.draw_casino(snap, now, w, h)

        # 8. not recognized: red flash, the screen tears, ACCESS DENIED
        if fail:
            fl = 0.42 * (1 - ease_out(t / 0.4))
            if fl > 0.004:
                snap.append_color(rgba(FingerprintFX.FAIL, fl), R_(0, 0, w, h))
            if t < 0.75:
                if now - self.tears_t > 0.045:
                    self.tears_t = now
                    rnd = random.Random()
                    self.tears = [(rnd.uniform(0, h), rnd.uniform(2, 34), rnd.uniform(-80, 80),
                                   rnd.choice((FingerprintFX.FAIL, (0.1, 0.9, 1), (1, 1, 1))),
                                   rnd.uniform(0.08, 0.35)) for _ in range(26)]
                k = 1 - t / 0.75
                for y, th, dx, c, a in self.tears:
                    snap.append_color(rgba(c, a * k), R_(dx, y, w, th))
            ta = clamp(t / 0.05) * (1 - ease_in((t - 1.4) / 0.5))
            if ta > 0:
                ty = cy + 200 if not small else cy - 170
                jit = random.uniform(-1, 1) * 10 * clamp(1 - t / 0.6)
                split = 4 + 10 * clamp(1 - t / 0.5) + (6 if random.random() < 0.08 else 0)
                self.put_text(snap, "denied", "ACCESS DENIED", f"{self.MONO} Bold 46",
                              cx + jit, ty, (1, 0.35, 0.42), ta, center=True, split=split)
                self.put_text(snap, "denied2", "BIOMETRIC SIGNATURE MISMATCH  //  RETRY",
                              f"{self.MONO} 13", cx, ty + 64, (1, 0.6, 0.65), ta * 0.9, center=True)

        # 8b. the wrong finger: scanned in red, then snipped (fingerfx _deny_draw)
        if self.state == "fail" and t < DENY_S:
            self.draw_deny(snap, now, w, h, t)

        # 9. recognized: ACCESS GRANTED, a welcome
        if match:
            ta = clamp((t - 0.35) / 0.15)
            if ta > 0:
                ty = cy + 200 if not small else cy - 170
                pop = 1 + 0.35 * (1 - ease_out((t - 0.35) / 0.35))
                spacing = int(18 * (1 - ease_out((t - 0.35) / 0.5)))
                txt = "ACCESS GRANTED"
                txt = (" " * (spacing // 6)).join(txt) if spacing >= 6 else txt
                snap.save()
                snap.translate(P_(cx, ty + 30))
                snap.scale(pop, pop)
                snap.translate(P_(-cx, -(ty + 30)))
                self.put_text(snap, "granted", txt, f"{self.MONO} Bold 46", cx, ty,
                              (0.6, 1, 0.75), ta, center=True, split=3 * (pop - 1) * 10)
                snap.restore()
                if self.name:
                    self.put_text(snap, "welcome", f"WELCOME BACK, {self.name}", f"{self.MONO} 15",
                                  cx, ty + 66, (0.75, 1, 0.85), clamp((t - 0.6) / 0.2), center=True)
            fl = 0.3 * (1 - ease_out(tb / 0.5)) if boom else 0
            fl = max(fl, ease_in((t - 1.35) / 0.4))      # white-out, then it warps away
            if fl > 0.004:
                snap.append_color(rgba((0.9, 1, 0.94), fl), R_(0, 0, w, h))

    def hud(self, snap, w, h, now, dt, col, red, green, fail, match):
        a = 0.85
        f_small = f"{self.MONO} 10"
        hud_col = mix(col, (1, 1, 1), 0.25)
        glitch = 3 if random.random() < 0.03 else 0
        if fail:
            status = "!! ACCESS DENIED – SIGNATURE MISMATCH"
        elif match:
            status = ">> IDENTITY CONFIRMED – DECRYPTING SESSION"
        elif self.state == "verify":
            status = ">> FULL BIOMETRIC IDENTIFICATION IN PROGRESS"
        elif self.state == "casino":
            status = ">> BONUS ROUND – PLACE YOUR BETS"
        elif self.touch_k > 0.5:
            status = ">> FINGER DETECTED – ANALYZING RIDGE PATTERN"
        else:
            status = "> AWAITING BIOMETRIC INPUT" + (" _" if int(now * 2) % 2 else "")
        x, y = 34, 30
        for i, (key, txt, font) in enumerate((
                ("t1", "WINSHELL // BIOMETRIC SECURITY CORE v7.3", f"{self.MONO} Bold 11"),
                ("t2", f"SESSION LOCKED  ·  ENCRYPTION AES-XTS-512  ·  {len(self.nodes)} NODES", f_small),
                ("t3", status, f"{self.MONO} Bold 12"))):
            self.put_text(snap, key, txt, font, x, y, hud_col if i < 2 else mix(col, (1, 1, 1), 0.5),
                          a, split=glitch)
            y += 22 if i < 2 else 26
        # uplink bar
        lvl = 0.6 + 0.4 * (0.5 + 0.5 * math.sin(now * 1.7))
        snap.append_color(rgba(col, 0.18), R_(x, y + 4, 260, 6))
        snap.append_color(rgba(col, 0.9), R_(x, y + 4, 260 * lvl, 6))
        self.put_text(snap, "up", f"UPLINK {int(lvl * 100):3d}%", f_small, x + 272, y - 2, hud_col, a)

        # hex dump, bottom left (a new line now and then)
        rate = 0.11 / (1 + 3 * self.touch_k + 6 * green + 4 * red)
        if now - self.hex_t > rate:
            self.hex_t = now
            self.hex = self.hex[1:] + [self.hex_line(random)]
        yb = h - 34 - len(self.hex) * 17
        for i, ln in enumerate(self.hex):
            k = (i + 1) / len(self.hex)
            self.put_text(snap, f"hex{i}", ln, f_small, 34, yb + i * 17, hud_col, a * k * 0.8)

        # bar graph, top right
        for i in range(len(self.bars)):
            if random.random() < 0.08 + 0.3 * self.touch_k:
                self.bar_goal[i] = random.random()
            self.bars[i] += (self.bar_goal[i] - self.bars[i]) * clamp(dt * 9)
        gx, gy, gh = w - 34 - len(self.bars) * 9, 34, 70
        self.put_text(snap, "sig", "SIGNAL ANALYSIS", f"{self.MONO} Bold 10", gx, gy - 4, hud_col, a)
        for i, v in enumerate(self.bars):
            bh = 4 + v * gh
            c = mix(col, (1, 1, 1), v * 0.5)
            snap.append_color(rgba(c, 0.25 + 0.6 * v), R_(gx + i * 9, gy + 18 + gh - bh, 6, bh))
        ent = 0.9 + 0.0999 * (0.5 + 0.5 * math.sin(now * 7.3))
        self.put_text(snap, "ent", f"ENTROPY {ent:.4f}   FREQ {120 + 40 * math.sin(now):6.2f} Hz",
                      f_small, gx, gy + gh + 26, hud_col, a)

        # the time to the millisecond, bottom right above Wi-Fi / battery
        tm = GLib.DateTime.new_now_local()
        txt = tm.format("%H:%M:%S") + f".{tm.get_microsecond() // 1000:03d}  ·  T+{now % 100000:09.3f}"
        lay = self.text("time", txt, f_small)
        self.put_text(snap, "time", txt, f_small, w - 40 - lay.get_pixel_size()[0], h - 84, hud_col, a)


# ── the fake FBI identification (after a match, before the boom) ──────────
VERIFY_STEPS = (                # start, end, name, log when done
    (0.30, 1.10, "FINGERPRINT", "MINUTIAE 47/47 · RIDGE FLOW OK · MATCH 99.87%"),
    (1.10, 2.05, "RETINA", "IRIS CODE 2048-BIT · HAMMING 0.081 · LIVE"),
    (2.05, 3.10, "FACE", "128 LANDMARKS · 3D DEPTH OK · CONF 0.9991"),
    (3.10, 3.70, "DNA", "STR 20/20 LOCI · HAPLOTYPE MATCH"),
    (3.70, 10.70, "ANATOMY", "PENIS DETECTED · 67.0 cm · CLASSIFICATION: LEGENDARY"),
    (10.70, 11.40, "DATABASE", "NCIC · INTERPOL · NSA · MI6 — NO WARRANTS"),
)
VERIFY_S = 12.0
AGENCIES = ("FBI NCIC", "INTERPOL I-24/7", "NSA XKEYSCORE", "CIA CLANDESTINE", "EUROPOL SIS II", "MI6 VAULT",
            "MOSSAD", "SWISS FEDPOL", "BUNDESNACHRICHTENDIENST", "AREA 51 PERSONNEL", "NASA ASTRONAUT CORPS",
            "HOGWARTS ALUMNI", "MEN IN BLACK", "SHIELD", "KGB ARCHIVE 1983", "POKÉDEX")


def _face_landmarks():
    pts = []
    for i in range(17):                                     # jaw
        a = math.pi - math.pi * i / 16
        pts.append((0.80 * math.cos(a) * (0.75 + 0.25 * math.sin(a) ** 0.3), -0.05 + 1.0 * math.sin(a), 0.1))
    for sx in (-1, 1):                                      # brows
        for x, y in ((0.62, -0.42), (0.48, -0.52), (0.32, -0.55), (0.16, -0.49)):
            pts.append((sx * x, y, 0.45))
    for sx in (-1, 1):                                      # eyes
        for k in range(8):
            a = k * TAU / 8
            pts.append((sx * 0.36 + 0.14 * math.cos(a), -0.28 + 0.06 * math.sin(a), 0.42))
    for y in (-0.38, -0.22, -0.06, 0.10):                   # nose
        pts.append((0.0, y, 0.55 + (y + 0.38) * 0.8))
    for x, y in ((-0.13, 0.18), (-0.06, 0.22), (0.0, 0.23), (0.06, 0.22), (0.13, 0.18)):
        pts.append((x, y, 0.6))
    for k in range(12):                                     # mouth
        a = k * TAU / 12
        pts.append((0.28 * math.cos(a), 0.47 + 0.09 * math.sin(a), 0.45))
    for i in range(1, 12):                                  # top of the head
        a = math.pi + math.pi * i / 12
        pts.append((0.82 * math.cos(a), -0.05 + 1.08 * math.sin(a), 0.1))
    for x, y in ((-0.5, -0.05), (0.5, -0.05), (-0.3, 0.15), (0.3, 0.15), (-0.55, 0.35), (0.55, 0.35),
                 (0, -0.75), (-0.4, -0.75), (0.4, -0.75), (0, 0.75)):   # cheeks, forehead, chin
        pts.append((x, y, 0.35))
    links = set()
    for i, (x, y, _z) in enumerate(pts):
        near = sorted(range(len(pts)), key=lambda j: (pts[j][0] - x) ** 2 + (pts[j][1] - y) ** 2)[1:4]
        for j in near:
            links.add((min(i, j), max(i, j)))
    return pts, sorted(links)


FACE_PTS, FACE_LINKS = _face_landmarks()


def _verify_draw(self, snap, now, w, h):
    t = now - self.t0
    G = (0.30, 1.00, 0.70)                  # terminal green
    C = (0.35, 0.85, 1.00)
    A = (1.00, 0.75, 0.25)
    k_in = ease_out(t / 0.35)
    k_out = 1 - ease_in((t - (VERIFY_S - 0.3)) / 0.3)
    k = min(k_in, k_out)
    if k <= 0:
        return
    snap.append_color(rgba((0, 0, 0), 0.55 * k), R_(0, 0, w, h))
    pw, ph = min(w - 60, 1080), min(h - 100, 580)
    px, py = (w - pw) / 2, (h - ph) / 2
    cy = py + ph / 2
    snap.push_clip(R_(px - 40, cy - (ph / 2 + 40) * k, pw + 80, (ph + 80) * k))
    panel = Gsk.RoundedRect()
    panel.init_from_rect(R_(px, py, pw, ph), 6)
    snap.append_outset_shadow(panel, rgba(G, 0.45), 0, 0, 0, 40)
    snap.push_rounded_clip(panel)
    snap.append_color(rgba((0.01, 0.04, 0.03), 0.9), R_(px, py, pw, ph))
    snap.append_repeating_linear_gradient(R_(px, py, pw, ph), P_(0, py), P_(0, py + 3),
                                          stops((0, rgba(G, 0.0)), (0.6, rgba(G, 0.0)),
                                                (0.6, rgba(G, 0.035)), (1, rgba(G, 0.035))))
    snap.pop()
    snap.append_border(panel, [1.5] * 4, [rgba(G, 0.9)] * 4)

    # title bar
    snap.append_color(rgba(G, 0.14), R_(px, py, pw, 40))
    blink = int(now * 3) % 2
    self.put_text(snap, "v_t", "FBI // BIOMETRIC IDENTIFICATION SYSTEM", f"{self.MONO} Bold 15",
                  px + 18, py + 9, G, 1.0, split=1.5 if random.random() < 0.05 else 0)
    case = f"CASE #{int(self.t0 * 1000) % 900000 + 100000}-X  ·  " + ("● REC" if blink else "  REC")
    lay = self.text("v_case", case, f"{self.MONO} Bold 11")
    self.put_text(snap, "v_case", case, f"{self.MONO} Bold 11", px + pw - 18 - lay.get_pixel_size()[0], py + 13,
                  (1, 0.3, 0.3), 1.0)

    # which step
    cur = None
    for i, (a, b, name, _log) in enumerate(VERIFY_STEPS):
        if a <= t < b:
            cur = (i, (t - a) / (b - a), name)
    if cur is None and t >= VERIFY_STEPS[-1][1]:
        cur = (len(VERIFY_STEPS) - 1, 1.0, VERIFY_STEPS[-1][2])

    # viewport
    vx, vy, vw, vh = px + 20, py + 56, pw * 0.47, ph - 56 - 64
    cr = snap.append_cairo(R_(vx, vy, vw, vh))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_source_rgba(0, 0.05, 0.03, 0.8)
    cr.rectangle(vx, vy, vw, vh)
    cr.fill()
    cr.set_line_width(0.6)
    cr.set_source_rgba(*G, 0.09)
    for gx in range(int(vw // 24) + 1):
        cr.move_to(vx + gx * 24, vy); cr.line_to(vx + gx * 24, vy + vh)
    for gy in range(int(vh // 24) + 1):
        cr.move_to(vx, vy + gy * 24); cr.line_to(vx + vw, vy + gy * 24)
    cr.stroke()
    cr.set_operator(cairo.OPERATOR_ADD)
    if cur is not None:
        i, p, name = cur
        fn = {"FINGERPRINT": _v_finger, "RETINA": _v_eye, "FACE": _v_face, "DNA": _v_dna,
              "ANATOMY": _v_anatomy, "DATABASE": _v_globe}[name]
        fn(self, cr, vx, vy, vw, vh, p, now, G, C, A)
    # viewport corners
    cr.set_source_rgba(*G, 0.9)
    cr.set_line_width(2)
    L = 18
    for sx, sy, x0, y0 in ((1, 1, vx, vy), (-1, 1, vx + vw, vy), (1, -1, vx, vy + vh), (-1, -1, vx + vw, vy + vh)):
        cr.move_to(x0 + sx * L, y0); cr.line_to(x0, y0); cr.line_to(x0, y0 + sy * L)
    cr.stroke()
    if cur is not None:
        label = {"FINGERPRINT": "FINGERPRINT · MINUTIAE EXTRACTION", "RETINA": "RETINA SCAN · LEFT EYE",
                 "FACE": "FACIAL RECOGNITION · 3D MESH", "DNA": "DNA SEQUENCING · STR", "ANATOMY": "ANATOMY SCAN · PENIS DETECTION",
                 "DATABASE": "GLOBAL DATABASE CROSS-CHECK"}[cur[2]]
        self.put_text(snap, "v_lab", label, f"{self.MONO} Bold 11", vx + 10, vy + 8, G, 0.95)
        pct = f"{int(cur[1] * 100):3d}%"
        self.put_text(snap, "v_pct", pct, f"{self.MONO} Bold 11", vx + vw - 48, vy + 8, G, 0.95)

    # the log, typed out
    lx, ly = vx + vw + 26, vy
    spin = "|/-\\"[int(now * 12) % 4]
    for i, (a, b, name, log) in enumerate(VERIFY_STEPS):
        if t < a:
            break
        done = t >= b
        head = f"{'[ OK ]' if done else '[ ' + spin + spin + ' ]'} {name}"
        self.put_text(snap, f"v_h{i}{done}", head, f"{self.MONO} Bold 13", lx, ly, G if done else A, 1.0)
        if done:
            n = int(clamp((t - b) * 90, 0, len(log)))
            self.put_text(snap, f"v_l{i}_{n}", log[:n] + ("█" if n < len(log) else ""), f"{self.MONO} 10.5",
                          lx + 14, ly + 21, mix(G, (1, 1, 1), 0.3), 0.85)
        else:
            p = (t - a) / (b - a)
            bw = pw - (lx - px) - 30
            snap.append_color(rgba(A, 0.2), R_(lx + 14, ly + 25, bw, 5))
            snap.append_color(rgba(A, 0.9), R_(lx + 14, ly + 25, bw * p, 5))
        ly += 46
    # overall progress
    pg = clamp(t / VERIFY_STEPS[-1][1])
    bx, by, bw = px + 20, py + ph - 42, pw - 40
    snap.append_color(rgba(G, 0.15), R_(bx, by, bw, 14))
    snap.append_color(rgba(G, 0.85), R_(bx, by, bw * pg, 14))
    for sx in range(0, int(bw), 12):
        snap.append_color(rgba((0, 0, 0), 0.35), R_(bx + sx, by, 2, 14))
    txt = f"IDENTITY VERIFICATION {int(pg * 100):3d}%   ·   ELAPSED 00:{t:06.3f}"
    self.put_text(snap, "v_all", txt, f"{self.MONO} Bold 11", bx, by - 20, G, 1.0)

    # the stamp
    st = t - VERIFY_STEPS[-1][1] + 0.1
    if st > 0:
        sk = ease_out(st / 0.18)
        sc = 2.4 - 1.4 * sk
        snap.save()
        snap.translate(P_(px + pw / 2, cy))
        snap.rotate(-11)
        snap.scale(sc, sc)
        lay1 = self.text("v_s1", "IDENTITY VERIFIED", f"{self.MONO} Bold 40")
        lay2 = self.text("v_s2", "CLEARANCE: OMEGA-BLACK", f"{self.MONO} Bold 18")
        w1, h1 = lay1.get_pixel_size()
        w2, _h2 = lay2.get_pixel_size()
        bwid = max(w1, w2) + 50
        box = Gsk.RoundedRect()
        box.init_from_rect(R_(-bwid / 2, -h1 - 18, bwid, h1 + 64), 8)
        red = (1.0, 0.28, 0.32)
        snap.append_color(rgba((0.05, 0, 0), 0.6 * sk), R_(-bwid / 2, -h1 - 18, bwid, h1 + 64))
        snap.append_border(box, [5] * 4, [rgba(red, sk)] * 4)
        snap.append_outset_shadow(box, rgba(red, 0.5 * sk), 0, 0, 0, 30)
        self.put_text(snap, "v_s1", "IDENTITY VERIFIED", f"{self.MONO} Bold 40", 0, -h1 - 6, red, sk, center=True,
                      split=2)
        self.put_text(snap, "v_s2", "CLEARANCE: OMEGA-BLACK", f"{self.MONO} Bold 18", 0, 6, red, sk, center=True)
        snap.restore()
        if st < 0.12:
            snap.append_color(rgba((1, 1, 1), 0.35 * (1 - st / 0.12)), R_(0, 0, w, h))
    snap.pop()


def _scanline(cr, x, y, w, h, p, col):
    sy = y + h * p
    g = cairo.LinearGradient(0, sy - 40, 0, sy)
    g.add_color_stop_rgba(0, *col, 0)
    g.add_color_stop_rgba(1, *col, 0.25)
    cr.set_source(g)
    cr.rectangle(x, sy - 40, w, 40)
    cr.fill()
    cr.set_source_rgba(*col, 0.95)
    cr.rectangle(x, sy - 1, w, 2)
    cr.fill()


def _v_finger(self, cr, x, y, w, h, p, now, G, C, A):
    if not hasattr(self, "_v_ridges"):
        rnd = random.Random(11)
        self._v_ridges = FingerprintFX.make_ridges(rnd)
        allp = [pt for seg in self._v_ridges for pt in seg]
        self._v_minutiae = [allp[rnd.randrange(len(allp))] for _ in range(47)]
    cx, cy, R = x + w / 2, y + h / 2 + 10, min(w, h) * 0.4
    cr.set_line_width(2.2)
    sy = y + h * p
    for seg in self._v_ridges:
        cr.move_to(cx + seg[0][0] * R, cy + seg[0][1] * R)
        for px_, py_ in seg[1:]:
            cr.line_to(cx + px_ * R, cy + py_ * R)
    lg = cairo.LinearGradient(0, y, 0, y + h)
    lg.add_color_stop_rgba(0, *G, 0.9)
    lg.add_color_stop_rgba(clamp(p), *G, 0.9)
    lg.add_color_stop_rgba(min(1, clamp(p) + 0.001), *G, 0.18)
    lg.add_color_stop_rgba(1, *G, 0.18)
    cr.set_source(lg)
    cr.stroke()
    shown = [(cx + mx * R, cy + my * R) for mx, my in self._v_minutiae if cy + my * R < sy]
    cr.set_line_width(0.8)
    cr.set_source_rgba(*C, 0.45)
    for (ax, ay), (bx, by) in zip(shown, shown[1:]):
        cr.move_to(ax, ay); cr.line_to(bx, by)
    cr.stroke()
    for i, (mx, my) in enumerate(shown):
        cr.set_source_rgba(*A, 0.95)
        cr.rectangle(mx - 3, my - 3, 6, 6)
        cr.set_line_width(1.2)
        cr.stroke()
        cr.arc(mx, my, 9 + 2 * math.sin(now * 6 + i), 0, TAU)
        cr.set_source_rgba(*A, 0.35)
        cr.stroke()
    _scanline(cr, x, y, w, h, p, G)


def _v_eye(self, cr, x, y, w, h, p, now, G, C, A):
    cx, cy = x + w / 2, y + h / 2 + 8
    ew, eh = w * 0.42, h * 0.26
    cr.set_line_width(2.5)
    cr.set_source_rgba(*C, 0.85)
    cr.move_to(cx - ew, cy)
    cr.curve_to(cx - ew * 0.4, cy - eh * 1.5, cx + ew * 0.4, cy - eh * 1.5, cx + ew, cy)
    cr.curve_to(cx + ew * 0.4, cy + eh * 1.5, cx - ew * 0.4, cy + eh * 1.5, cx - ew, cy)
    cr.stroke_preserve()
    cr.save()
    cr.clip()
    ir = eh * 1.05
    look = math.sin(now * 2.2) * ew * 0.12
    ix = cx + look
    rnd = random.Random(3)
    for i in range(140):                                   # iris fibres
        a = i * TAU / 140 + rnd.uniform(-0.02, 0.02)
        r1 = ir * rnd.uniform(0.38, 0.55)
        r2 = ir * rnd.uniform(0.75, 1.0)
        c = mix(C, G, rnd.random())
        cr.set_source_rgba(*c, 0.55 + 0.4 * rnd.random())
        cr.set_line_width(rnd.uniform(0.6, 1.8))
        cr.move_to(ix + math.cos(a) * r1, cy + math.sin(a) * r1)
        cr.line_to(ix + math.cos(a) * r2, cy + math.sin(a) * r2)
        cr.stroke()
    pupil = ir * (0.32 + 0.12 * ease_out(p) + 0.03 * math.sin(now * 9))
    cr.set_operator(cairo.OPERATOR_OVER)
    cr.set_source_rgba(0, 0, 0, 1)
    cr.arc(ix, cy, pupil, 0, TAU)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.arc(ix + pupil * 0.5, cy - pupil * 0.6, pupil * 0.25, 0, TAU)
    cr.fill()
    cr.set_operator(cairo.OPERATOR_ADD)
    cr.restore()
    # reticle
    cr.set_line_width(1.4)
    for r, a0, sp in ((ir * 1.35, now * 1.5, 1), (ir * 1.6, -now, -1)):
        cr.set_source_rgba(*G, 0.8)
        for q in range(4):
            a = a0 + q * TAU / 4
            cr.arc(ix, cy, r, a, a + 0.9)
            cr.stroke()
    cr.set_source_rgba(*G, 0.6)
    cr.move_to(ix - ir * 1.9, cy); cr.line_to(ix - ir * 1.1, cy)
    cr.move_to(ix + ir * 1.1, cy); cr.line_to(ix + ir * 1.9, cy)
    cr.move_to(ix, cy - ir * 1.9); cr.line_to(ix, cy - ir * 1.1)
    cr.move_to(ix, cy + ir * 1.1); cr.line_to(ix, cy + ir * 1.9)
    cr.stroke()
    # iris code
    rnd = random.Random(int(now * 15))
    bs = 7
    gx0, gy0 = x + 14, y + h - 14 - 4 * (bs + 2)
    for row in range(4):
        for col in range(int((w - 28) // (bs + 2))):
            if rnd.random() < 0.5:
                cr.set_source_rgba(*G, 0.25 + 0.6 * (col / ((w - 28) / (bs + 2)) < p))
                cr.rectangle(gx0 + col * (bs + 2), gy0 + row * (bs + 2), bs, bs)
                cr.fill()
    _scanline(cr, x, y, w, h * 0.78, (p * 2.5) % 1.0, C)


def _v_face(self, cr, x, y, w, h, p, now, G, C, A):
    cx, cy, S = x + w / 2, y + h / 2 + 10, min(w, h) * 0.36
    yaw = math.sin(now * 1.6) * 0.45
    pitch = math.sin(now * 1.1) * 0.12
    proj = []
    for px_, py_, pz in FACE_PTS:
        z = pz + 0.25 * math.sqrt(max(0, 1 - px_ * px_))
        X = px_ * math.cos(yaw) + z * math.sin(yaw)
        Z = -px_ * math.sin(yaw) + z * math.cos(yaw)
        Y = py_ * math.cos(pitch) - Z * math.sin(pitch)
        proj.append((cx + X * S, cy + Y * S, Z))
    sy = y + h * clamp(p * 1.4)
    cr.set_line_width(0.9)
    for i, j in FACE_LINKS:
        a, b = proj[i], proj[j]
        if a[1] > sy and b[1] > sy:
            continue
        depth = 0.35 + 0.4 * (a[2] + b[2]) / 2
        cr.set_source_rgba(*C, clamp(depth))
        cr.move_to(a[0], a[1]); cr.line_to(b[0], b[1])
        cr.stroke()
    for i, (px_, py_, z) in enumerate(proj):
        if py_ > sy:
            continue
        pop = 1 + 1.5 * clamp(1 - (sy - py_) / 30)
        cr.set_source_rgba(*mix(G, (1, 1, 1), 0.3), 0.9)
        cr.arc(px_, py_, 1.8 * pop, 0, TAU)
        cr.fill()
    # bounding box + label
    xs = [q[0] for q in proj]
    ys = [q[1] for q in proj]
    bx0, by0, bx1, by1 = min(xs) - 14, min(ys) - 14, max(xs) + 14, max(ys) + 14
    cr.set_source_rgba(*A, 0.9)
    cr.set_line_width(2)
    L = 16
    for sx, sy2, X0, Y0 in ((1, 1, bx0, by0), (-1, 1, bx1, by0), (1, -1, bx0, by1), (-1, -1, bx1, by1)):
        cr.move_to(X0 + sx * L, Y0); cr.line_to(X0, Y0); cr.line_to(X0, Y0 + sy2 * L)
    cr.stroke()
    if p > 0.75:
        cr.set_source_rgba(*A, 0.9)
        cr.rectangle(bx0, by1 + 4, (bx1 - bx0) * ease_out((p - 0.75) / 0.25), 3)
        cr.fill()
    _scanline(cr, x, y, w, h, clamp(p * 1.4), G)


def _v_dna(self, cr, x, y, w, h, p, now, G, C, A):
    cy = y + h / 2
    amp = h * 0.26
    n = 34
    bases = "ACGT"
    cols = {"A": (1, 0.4, 0.4), "C": (0.4, 0.8, 1), "G": (0.4, 1, 0.5), "T": (1, 0.85, 0.3)}
    rnd = random.Random(7)
    for i in range(n):
        f = i / (n - 1)
        px_ = x + 20 + f * (w - 40)
        ph = f * 4 * math.pi + now * 4
        y1, y2 = cy + math.sin(ph) * amp, cy + math.sin(ph + math.pi) * amp
        d1 = 0.5 + 0.5 * math.cos(ph)
        b = rnd.choice(bases)
        cr.set_line_width(2)
        cr.set_source_rgba(*cols[b], 0.3 + 0.5 * min(d1, 1 - d1) * 2)
        cr.move_to(px_, y1); cr.line_to(px_, y2)
        cr.stroke()
        for yy, d in ((y1, d1), (y2, 1 - d1)):
            cr.set_source_rgba(*C, 0.35 + 0.65 * d)
            cr.arc(px_, yy, 2.5 + 2.5 * d, 0, TAU)
            cr.fill()
    rnd = random.Random(int(now * 20))
    seq = "".join(rnd.choice(bases) for _ in range(60))
    self._v_dna_seq = seq
    _scanline(cr, x, y, w, h, (p * 1.8) % 1.0, G)


def _v_globe(self, cr, x, y, w, h, p, now, G, C, A):
    cx, cy, R = x + w * 0.5, y + h * 0.46, min(w, h) * 0.34
    rot = now * 0.9
    cr.set_line_width(1)
    cr.set_source_rgba(*C, 0.6)
    cr.arc(cx, cy, R, 0, TAU)
    cr.stroke()
    for k in range(9):
        lon = rot + k * math.pi / 9
        rx = abs(math.cos(lon)) * R
        if rx < 1:
            continue
        cr.save()
        cr.translate(cx, cy)
        cr.scale(rx / R, 1)
        cr.arc(0, 0, R, 0, TAU)
        cr.restore()
        cr.set_source_rgba(*C, 0.35)
        cr.stroke()
    for k in range(1, 6):
        lat = -math.pi / 2 + k * math.pi / 6
        yy = cy + math.sin(lat) * R
        rr = math.cos(lat) * R
        cr.set_source_rgba(*C, 0.3)
        cr.move_to(cx - rr, yy); cr.line_to(cx + rr, yy)
        cr.stroke()
    rnd = random.Random(5)
    for i in range(16):
        lat, lon = rnd.uniform(-1.1, 1.1), rnd.uniform(0, TAU)
        l = lon + rot
        if math.cos(l) < 0:
            continue
        px_, py_ = cx + math.sin(l) * math.cos(lat) * R, cy + math.sin(lat) * R
        pr = (now * 1.5 + i * 0.37) % 1.0
        cr.set_source_rgba(*A, 1 - pr)
        cr.arc(px_, py_, 3 + pr * 18, 0, TAU)
        cr.stroke()
        cr.arc(px_, py_, 2.5, 0, TAU)
        cr.fill()
    # agencies flipping by
    idx = int(now * 14) % len(AGENCIES)
    self._v_agency = AGENCIES[idx]


def _verify_text(self, snap, now, w, h):
    """Texts that the cairo viewports want (Pango goes through GSK)."""
    t = now - self.t0
    for a, b, name, _log in VERIFY_STEPS:
        if a <= t < b:
            pw, ph = min(w - 60, 1080), min(h - 100, 580)
            px, py = (w - pw) / 2, (h - ph) / 2
            vx, vy, vw, vh = px + 20, py + 56, pw * 0.47, ph - 56 - 64
            if name == "DNA" and getattr(self, "_v_dna_seq", None):
                self.put_text(snap, "v_dna", self._v_dna_seq[:44], f"{self.MONO} Bold 11", vx + 14, vy + vh - 24,
                              (0.4, 1, 0.6), 0.9)
            if name == "DATABASE" and getattr(self, "_v_agency", None):
                self.put_text(snap, "v_ag", f"QUERYING {self._v_agency} …", f"{self.MONO} Bold 13",
                              vx + vw / 2, vy + vh - 30, (1, 0.75, 0.25), 1.0, center=True)
            if name == "FACE" and (t - a) / (b - a) > 0.75:
                self.put_text(snap, "v_face", f"SUBJECT IDENTIFIED: {self.name or 'USER'}", f"{self.MONO} Bold 13",
                              vx + vw / 2, vy + vh - 30, (1, 0.75, 0.25), 1.0, center=True)


def _v_anatomy(self, cr, x, y, w, h, p, now, G, C, A):
    """The joke scan: a radar, then a big censor bar – nothing is drawn."""
    cx, cy, R = x + w / 2, y + h / 2 + 6, min(w, h) * 0.36
    cr.set_line_width(1)
    for k in range(1, 5):
        cr.set_source_rgba(*G, 0.25)
        cr.arc(cx, cy, R * k / 4, 0, TAU)
        cr.stroke()
    head = now * 4
    for i in range(16):
        f = i / 16
        cr.set_source_rgba(*G, (1 - f) * 0.35)
        cr.move_to(cx, cy)
        cr.arc(cx, cy, R, head - f * 1.2 - 0.08, head - f * 1.2)
        cr.close_path()
        cr.fill()
    rnd = random.Random(int(now * 3))
    for _ in range(5):
        a, r = rnd.uniform(0, TAU), rnd.uniform(0.2, 0.9) * R
        cr.set_source_rgba(*A, 0.9)
        cr.arc(cx + math.cos(a) * r, cy + math.sin(a) * r, 3, 0, TAU)
        cr.fill()
    if p > 0.45:
        # the outline, a doodle in wireframe, traced from left to right
        k = ease_out((p - 0.45) / 0.3)
        sz = min(w, h) * 0.13
        ox, oy = cx - 0.2 * sz, cy - 22
        cr.save()
        cr.rectangle(x, y, (ox - 2.4 * sz - x) + 4.6 * sz * k, h)
        cr.clip()
        for width, a in ((7, 0.25), (2.4, 1.0)):
            cr.set_line_width(width)
            cr.set_source_rgba(*mix(G, (1, 1, 1), 0.3), a)
            for dy in (-0.5, 0.5):
                cr.new_sub_path()
                cr.arc(ox - 1.65 * sz, oy + dy * sz, 0.6 * sz, 0, TAU)
            hh, x0, x1 = 0.42 * sz, ox - 1.15 * sz, ox + 1.55 * sz
            cr.move_to(x0, oy - hh)
            cr.line_to(x1, oy - hh)
            cr.arc(x1, oy, hh, -math.pi / 2, math.pi / 2)
            cr.line_to(x0, oy + hh)
            cr.move_to(x1 - 0.15 * sz, oy - hh)
            cr.curve_to(x1 - 0.35 * sz, oy - hh * 0.3, x1 - 0.35 * sz, oy + hh * 0.3, x1 - 0.15 * sz, oy + hh)
            cr.stroke()
        cr.restore()
        if k > 0.95:                                      # measuring it
            yy = oy + 1.25 * sz
            cr.set_line_width(1.4)
            cr.set_source_rgba(*A, 0.9)
            xa, xb = ox - 1.15 * sz, ox + 1.97 * sz
            cr.move_to(xa, yy); cr.line_to(xb, yy)
            for xe, d in ((xa, 1), (xb, -1)):
                cr.move_to(xe, yy - 6); cr.line_to(xe, yy + 6)
                cr.move_to(xe, yy); cr.line_to(xe + d * 9, yy - 5)
                cr.move_to(xe, yy); cr.line_to(xe + d * 9, yy + 5)
            cr.stroke()
    mx, my, mw = x + 20, y + h - 40, w - 40               # the size meter, overflowing
    fill = clamp(p * 1.6, 0, 1.0)
    cr.set_source_rgba(*G, 0.2)
    cr.rectangle(mx, my, mw, 10)
    cr.fill()
    cr.set_source_rgba(*(A if fill < 1 else (1, 0.3, 0.3)), 0.95)
    cr.rectangle(mx, my, mw * fill, 10)
    cr.fill()


def _anatomy_text(self, snap, now, w, h, t):
    a, b = VERIFY_STEPS[4][0], VERIFY_STEPS[4][1]
    if not a <= t < b:
        return
    p = (t - a) / (b - a)
    pw, ph = min(w - 60, 1080), min(h - 100, 580)
    px, py = (w - pw) / 2, (h - ph) / 2
    vx, vy, vw, vh = px + 20, py + 56, pw * 0.47, ph - 56 - 64
    cx, cy = vx + vw / 2, vy + vh / 2 + 6
    if p <= 0.45:
        dots = "." * (int(now * 6) % 4)
        self.put_text(snap, f"an1{dots}", f"SCANNING LOWER REGION{dots}", f"{self.MONO} Bold 15", cx, cy + 70,
                      (1, 0.75, 0.25), 1.0, center=True)
    else:
        self.put_text(snap, "an3", "PENIS DETECTED", f"{self.MONO} Bold 17", cx, cy + 60,
                      (1, 0.3, 0.35), 1.0 if int(now * 6) % 2 else 0.4, center=True,
                      split=3 if random.random() < 0.2 else 0)
    sz = "SIZE: " + ("CALCULATING…" if p < 0.62 else "ERROR – OUT OF RANGE")
    self.put_text(snap, f"an4{p < 0.62}", sz, f"{self.MONO} Bold 11", vx + 20, vy + vh - 60, (1, 0.75, 0.25), 1.0)


def _verify_text2(self, snap, now, w, h):
    _verify_text(self, snap, now, w, h)
    _anatomy_text(self, snap, now, w, h, now - self.t0)


# ── the casino bonus round (after the FBI, before the boom) ─────────────
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

CASINO_S = 6.6
SIXSEVEN_AT = 3.7               # the finale takes over
ROULETTE = [0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20, 14,
            31, 9, 22, 18, 29, 7, 28, 12, 35, 3, 26]
REDS = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
SLOT_SYMS = ["🍒", "🍋", "🔔", "⭐", "💎", "6️⃣", "7️⃣", "🍀", "🤑", "🤲", "🍉", "💰"]
SLOT_STOP = ("6️⃣", "7️⃣", "🤲")
WHEEL = [("67", (0.95, 0.25, 0.85)), ("x2", (0.25, 0.6, 1)), ("💀", (0.2, 0.2, 0.25)), ("JACKPOT", (1, 0.75, 0.1)),
         ("x10", (0.2, 0.85, 0.4)), ("BANKRUPT", (0.9, 0.15, 0.2)), ("UNLOCK", (0.3, 0.9, 1)), ("🤑", (1, 0.5, 0.1))]
FONT_CACHE = {}


def ctext(cr, text, font, x, y, col, a=1.0, center=True, vcenter=True):
    lay = PangoCairo.create_layout(cr)
    fd = FONT_CACHE.get(font)
    if fd is None:
        fd = FONT_CACHE[font] = Pango.FontDescription.from_string(font)
    lay.set_font_description(fd)
    lay.set_text(text, -1)
    tw, th = lay.get_pixel_size()
    cr.move_to(x - (tw / 2 if center else 0), y - (th / 2 if vcenter else 0))
    cr.set_source_rgba(*col, a)
    PangoCairo.show_layout(cr, lay)
    return tw, th


def rrect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


def card(cr, x, y, w, h, rank, suit, flip):
    """flip: 0 back, 1 face (in between it turns)."""
    sx = abs(math.cos(clamp(flip) * math.pi))
    face = flip >= 0.5
    cr.save()
    cr.translate(x + w / 2, y + h / 2)
    cr.scale(max(0.02, sx), 1)
    rrect(cr, -w / 2, -h / 2, w, h, 6)
    if face:
        cr.set_source_rgb(0.98, 0.97, 0.94)
        cr.fill_preserve()
        cr.set_source_rgb(0.3, 0.3, 0.3)
        cr.set_line_width(1)
        cr.stroke()
        red = suit in "♥♦"
        col = (0.85, 0.1, 0.15) if red else (0.08, 0.08, 0.1)
        ctext(cr, rank, "DejaVu Sans Bold 14", -w / 2 + 12, -h / 2 + 13, col)
        ctext(cr, suit, "DejaVu Sans 12", -w / 2 + 12, -h / 2 + 30, col)
        ctext(cr, suit, "DejaVu Sans 30", 0, 4, col)
    else:
        cr.set_source_rgb(0.55, 0.05, 0.12)
        cr.fill_preserve()
        cr.set_source_rgb(1, 0.85, 0.4)
        cr.set_line_width(2)
        cr.stroke()
        rrect(cr, -w / 2 + 6, -h / 2 + 6, w - 12, h - 12, 4)
        cr.set_line_width(1)
        cr.stroke()
        ctext(cr, "67", "DejaVu Sans Bold 14", 0, 0, (1, 0.85, 0.4))
    cr.restore()


def _c_slot(self, cr, x, y, w, h, t, now):
    rrect(cr, x, y, w, h, 14)
    g = cairo.LinearGradient(0, y, 0, y + h)
    g.add_color_stop_rgb(0, 0.55, 0.05, 0.1)
    g.add_color_stop_rgb(1, 0.25, 0.0, 0.05)
    cr.set_source(g)
    cr.fill()
    ctext(cr, "★ SLOT 67 ★", "DejaVu Sans Bold 16", x + w / 2, y + 20, (1, 0.85, 0.3))
    rw, rh = (w - 60) / 3, h - 90
    sym_h = rh / 3
    for r in range(3):
        rx, ry = x + 20 + r * (rw + 10), y + 40
        rrect(cr, rx, ry, rw, rh, 8)
        cr.set_source_rgb(0.97, 0.95, 0.9)
        cr.fill()
        stop = 1.1 + r * 0.55
        target = SLOT_SYMS.index(SLOT_STOP[r]) + len(SLOT_SYMS) * 6
        pos = target - (1 - ease_out(clamp(t / stop)) ** 1) * len(SLOT_SYMS) * 5 if t < stop else target
        if t >= stop:                                   # a little bounce when it stops
            pos = target - 0.12 * math.exp(-(t - stop) * 14) * math.sin((t - stop) * 40)
        cr.save()
        rrect(cr, rx, ry, rw, rh, 8)
        cr.clip()
        base = math.floor(pos)
        for k in range(-2, 3):
            idx = (base + k) % len(SLOT_SYMS)
            sy = ry + rh / 2 + (k - (pos - base)) * sym_h
            blur = t < stop
            ctext(cr, SLOT_SYMS[idx], f"Noto Color Emoji {int(sym_h * 0.45)}", rx + rw / 2, sy,
                  (0, 0, 0), 0.55 if blur else 1.0)
        sh = cairo.LinearGradient(0, ry, 0, ry + rh)
        sh.add_color_stop_rgba(0, 0, 0, 0, 0.55)
        sh.add_color_stop_rgba(0.3, 0, 0, 0, 0)
        sh.add_color_stop_rgba(0.7, 0, 0, 0, 0)
        sh.add_color_stop_rgba(1, 0, 0, 0, 0.55)
        cr.set_source(sh)
        cr.paint()
        cr.restore()
    cr.set_source_rgba(1, 0.2, 0.3, 0.9)
    cr.set_line_width(3)
    cr.move_to(x + 12, y + 40 + rh / 2)
    cr.line_to(x + w - 12, y + 40 + rh / 2)
    cr.stroke()
    if t > 2.3:
        blink = int(now * 8) % 2
        ctext(cr, "6 · 7 · 🤲  WIN!", "DejaVu Sans Bold 18", x + w / 2, y + h - 24, (1, 0.9, 0.3) if blink else (1, 1, 1))
    # bulbs round the machine
    n = 22
    for i in range(n):
        f = i / n
        per = 2 * (w + h)
        d = f * per
        if d < w:
            bx, by = x + d, y
        elif d < w + h:
            bx, by = x + w, y + d - w
        elif d < 2 * w + h:
            bx, by = x + w - (d - w - h), y + h
        else:
            bx, by = x, y + h - (d - 2 * w - h)
        on = (i + int(now * 10)) % 3 == 0
        cr.set_source_rgba(1, 0.85, 0.3, 1 if on else 0.25)
        cr.arc(bx, by, 4, 0, TAU)
        cr.fill()


def _c_roulette(self, cr, x, y, w, h, t, now):
    cx, cy, R = x + w / 2, y + h / 2 + 8, min(w, h) * 0.42
    n = len(ROULETTE)
    step = TAU / n
    i7 = ROULETTE.index(7)
    T = 2.9
    p = ease_out(clamp(t / T))
    rot = (-math.pi / 2 - i7 * step - step / 2) + (1 - p) * 5 * TAU
    cr.set_source_rgb(0.35, 0.2, 0.08)
    cr.arc(cx, cy, R * 1.08, 0, TAU)
    cr.fill()
    for i, num in enumerate(ROULETTE):
        a0 = rot + i * step
        col = (0.1, 0.6, 0.2) if num == 0 else ((0.8, 0.08, 0.1) if num in REDS else (0.08, 0.08, 0.08))
        cr.move_to(cx, cy)
        cr.arc(cx, cy, R, a0, a0 + step)
        cr.close_path()
        cr.set_source_rgb(*col)
        cr.fill()
        am = a0 + step / 2
        cr.save()
        cr.translate(cx + math.cos(am) * R * 0.86, cy + math.sin(am) * R * 0.86)
        cr.rotate(am + math.pi / 2)
        ctext(cr, str(num), "DejaVu Sans Bold 7", 0, 0, (1, 1, 1))
        cr.restore()
    cr.set_source_rgb(0.75, 0.6, 0.2)
    cr.arc(cx, cy, R * 0.62, 0, TAU)
    cr.fill()
    cr.set_source_rgb(0.3, 0.15, 0.05)
    cr.arc(cx, cy, R * 0.5, 0, TAU)
    cr.fill()
    for k in range(4):
        a = rot * 1.0 + k * math.pi / 2
        cr.set_source_rgb(0.9, 0.8, 0.4)
        cr.set_line_width(3)
        cr.move_to(cx, cy)
        cr.line_to(cx + math.cos(a) * R * 0.45, cy + math.sin(a) * R * 0.45)
        cr.stroke()
    # the ball: outer track, spiralling in, sits in 7
    pb = ease_out(clamp(t / (T + 0.2)))
    ba = -math.pi / 2 - (1 - pb) * 8 * TAU
    br = R * (1.0 - 0.2 * ease_in(clamp((t - 1.6) / 1.4)))
    if t > T:
        ba = rot + i7 * step + step / 2
        br = R * 0.8
    cr.set_source_rgb(1, 1, 1)
    cr.arc(cx + math.cos(ba) * br, cy + math.sin(ba) * br, 5, 0, TAU)
    cr.fill()
    if t > T + 0.1:
        ctext(cr, "7 RED — WIN ×35", "DejaVu Sans Bold 14", cx, y + h - 12,
              (1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))
    ctext(cr, "ROULETTE", "DejaVu Sans Bold 13", cx, y + 10, (1, 0.85, 0.3))


def _c_wheel(self, cr, x, y, w, h, t, now):
    cx, cy, R = x + w / 2, y + h / 2 + 10, min(w, h) * 0.4
    n = len(WHEEL)
    step = TAU / n
    T = 3.2
    p = ease_out(clamp(t / T))
    rot = (-math.pi / 2 - 0 * step - step / 2) + (1 - p) * 6 * TAU     # lands on "67"
    for i, (lab, col) in enumerate(WHEEL):
        a0 = rot + i * step
        cr.move_to(cx, cy)
        cr.arc(cx, cy, R, a0, a0 + step)
        cr.close_path()
        cr.set_source_rgb(*col)
        cr.fill_preserve()
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(2)
        cr.stroke()
        am = a0 + step / 2
        cr.save()
        cr.translate(cx + math.cos(am) * R * 0.62, cy + math.sin(am) * R * 0.62)
        cr.rotate(am)
        ctext(cr, lab, "DejaVu Sans Bold 10", 0, 0, (1, 1, 1))
        cr.restore()
    cr.set_source_rgb(1, 0.85, 0.3)
    cr.arc(cx, cy, R * 0.14, 0, TAU)
    cr.fill()
    for i in range(16):                                  # pegs, blinking
        a = rot + i * TAU / 16
        cr.set_source_rgba(1, 1, 0.7, 1 if (i + int(now * 8)) % 2 else 0.4)
        cr.arc(cx + math.cos(a) * R * 1.04, cy + math.sin(a) * R * 1.04, 3, 0, TAU)
        cr.fill()
    cr.set_source_rgb(1, 0.25, 0.3)                      # the pointer
    cr.move_to(cx - 12, cy - R - 16)
    cr.line_to(cx + 12, cy - R - 16)
    cr.line_to(cx, cy - R + 6)
    cr.close_path()
    cr.fill()
    if t > T:
        ctext(cr, "67!!!", "DejaVu Sans Bold 16", cx, y + h - 12, (1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))
    ctext(cr, "SPIN TO WIN", "DejaVu Sans Bold 13", cx, y + 8, (1, 0.85, 0.3))


def _c_table(cr, x, y, w, h, title):
    rrect(cr, x, y, w, h, 18)
    g = cairo.RadialGradient(x + w / 2, y + h / 2, 10, x + w / 2, y + h / 2, w * 0.7)
    g.add_color_stop_rgb(0, 0.05, 0.45, 0.2)
    g.add_color_stop_rgb(1, 0.01, 0.2, 0.08)
    cr.set_source(g)
    cr.fill_preserve()
    cr.set_source_rgb(0.55, 0.35, 0.1)
    cr.set_line_width(6)
    cr.stroke()
    ctext(cr, title, "DejaVu Sans Bold 13", x + w / 2, y + 16, (1, 0.85, 0.3))


def _c_blackjack(self, cr, x, y, w, h, t, now):
    _c_table(cr, x, y, w, h, "BLACKJACK")
    cw, chh = 48, 68
    dealer = [("K", "♣", 0.25, 0.4), ("9", "♣", 0.55, 2.4)]
    player = [("6", "♥", 0.4, 0.55), ("7", "♠", 0.7, 0.85), ("8", "♦", 1.6, 1.75)]
    ctext(cr, "DEALER", "DejaVu Sans Bold 9", x + 40, y + 46, (1, 1, 1), 0.7)
    ctext(cr, "YOU", "DejaVu Sans Bold 9", x + 40, y + h - 58, (1, 1, 1), 0.7)
    for row, cards, cy0 in ((0, dealer, y + 36), (1, player, y + h - 92)):
        for i, (rk, su, deal, face) in enumerate(cards):
            if t < deal:
                continue
            fly = ease_out((t - deal) / 0.25)
            tx = x + 74 + i * (cw + 8)
            sx, sy = x + w - 30, y - 20
            cx_ = sx + (tx - sx) * fly
            cy_ = sy + (cy0 - sy) * fly
            card(cr, cx_, cy_, cw, chh, rk, su, clamp((t - face) / 0.2))
    if t > 1.8:
        ctext(cr, "6 + 7 + 8 = 21", "DejaVu Sans Bold 13", x + w * 0.7, y + h - 58, (1, 1, 1))
    if t > 2.6:
        ctext(cr, "BLACKJACK! YOU WIN", "DejaVu Sans Bold 15", x + w / 2, y + h / 2 + 2,
              (1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))


def _c_poker(self, cr, x, y, w, h, t, now):
    _c_table(cr, x, y, w, h, "TEXAS HOLD'EM")
    hand = [("10", "♠"), ("J", "♠"), ("Q", "♠"), ("K", "♠"), ("A", "♠")]
    cw, chh = 50, 72
    total = 5 * cw + 4 * 10
    for i, (rk, su) in enumerate(hand):
        deal = 0.2 + i * 0.12
        if t < deal:
            continue
        fly = ease_out((t - deal) / 0.3)
        tx = x + (w - total) / 2 + i * (cw + 10)
        ty = y + h / 2 - chh / 2 + 4 - (8 * math.sin(now * 6 + i) if t > 2.3 else 0)
        cx_ = x + w / 2 + (tx - x - w / 2) * fly
        card(cr, cx_, ty, cw, chh, rk, su, clamp((t - (1.0 + i * 0.25)) / 0.2))
    if t > 2.3:
        ctext(cr, "ROYAL FLUSH", "DejaVu Sans Bold 16", x + w / 2, y + h - 18,
              (1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))


def _casino_draw(self, snap, now, w, h):
    t = now - self.t0
    k_in = ease_out(t / 0.3)
    k_out = 1 - ease_in((t - (CASINO_S - 0.25)) / 0.25)
    k = min(k_in, k_out)
    if k <= 0:
        return
    snap.append_color(rgba((0.02, 0, 0.03), 0.7 * k), R_(0, 0, w, h))
    pw, ph = min(w - 40, 1240), min(h - 60, 700)
    px, py = (w - pw) / 2, (h - ph) / 2
    gold = (1, 0.8, 0.25)
    panel = Gsk.RoundedRect()
    panel.init_from_rect(R_(px, py, pw, ph), 16)
    snap.save()
    snap.translate(P_(w / 2, h / 2))
    sc = 0.85 + 0.15 * k
    snap.scale(sc, sc)
    snap.translate(P_(-w / 2, -h / 2))
    snap.append_outset_shadow(panel, rgba((1, 0.3, 0.8), 0.5 * k), 0, 0, 0, 50)
    snap.push_rounded_clip(panel)
    snap.append_linear_gradient(R_(px, py, pw, ph), P_(px, py), P_(px, py + ph),
                                stops((0, rgba((0.18, 0.02, 0.12), 0.97)), (1, rgba((0.05, 0.0, 0.08), 0.97))))
    cr = snap.append_cairo(R_(px, py, pw, ph))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    ctext(cr, "♠ ♥  WINSHELL CASINO ROYALE  ♦ ♣", "DejaVu Sans Bold 24", px + pw / 2, py + 30, gold)
    ctext(cr, "BONUS ROUND · HOUSE ALWAYS LOSES", "DejaVu Sans Mono Bold 11", px + pw / 2, py + 58,
          (1, 0.6, 0.9))
    gx, gy = px + 20, py + 80
    gw, gh = pw - 40, ph - 100
    col_w = (gw - 40) / 3
    top_h = gh * 0.56
    _c_slot(self, cr, gx, gy, col_w, top_h, t, now)
    _c_roulette(self, cr, gx + col_w + 20, gy, col_w, top_h, t, now)
    _c_wheel(self, cr, gx + 2 * (col_w + 20), gy, col_w, top_h, t, now)
    bh = gh - top_h - 20
    _c_blackjack(self, cr, gx, gy + top_h + 20, gw / 2 - 10, bh, t, now)
    _c_poker(self, cr, gx + gw / 2 + 10, gy + top_h + 20, gw / 2 - 10, bh, t, now)
    # chasing marquee bulbs round the panel
    n = 64
    for i in range(n):
        f = i / n
        per = 2 * (pw + ph)
        d = f * per
        if d < pw:
            bx, by = px + d, py + 6
        elif d < pw + ph:
            bx, by = px + pw - 6, py + d - pw
        elif d < 2 * pw + ph:
            bx, by = px + pw - (d - pw - ph), py + ph - 6
        else:
            bx, by = px + 6, py + ph - (d - 2 * pw - ph)
        on = (i + int(now * 14)) % 4 < 2
        cr.set_source_rgba(1, 0.85 if on else 0.5, 0.3, 1 if on else 0.3)
        cr.arc(bx, by, 4.5, 0, TAU)
        cr.fill()
    snap.pop()
    snap.append_border(panel, [3] * 4, [rgba(gold, k)] * 4)
    snap.restore()

    # the finale: SIX SEVEN
    ts = t - SIXSEVEN_AT
    if ts > 0:
        self.draw_sixseven(snap, now, w, h, ts, k_out)


def _sixseven(self, snap, now, w, h, ts, k_out):
    k = ease_out(ts / 0.25) * k_out
    snap.append_color(rgba((0.05, 0, 0.08), 0.75 * k), R_(0, 0, w, h))
    # rain of money
    if not hasattr(self, "_rain") or self._rain_t != self.t0:
        rnd = random.Random()
        self._rain_t = self.t0
        self._rain = [(rnd.uniform(0, 1), rnd.uniform(-1.2, 0), rnd.uniform(0.5, 1.2), rnd.choice("🪙💰💵🤑💎🎰🤲"),
                       rnd.randint(22, 54), rnd.uniform(-400, 400)) for _ in range(110)]
    cr = snap.append_cairo(R_(0, 0, w, h))
    for fx_, fy, sp, g, sz, rot in self._rain:
        yy = (fy + ts * sp) * h * 1.2
        if yy < -60 or yy > h + 60:
            continue
        cr.save()
        cr.translate(fx_ * w, yy)
        cr.rotate(math.radians(rot * ts))
        ctext(cr, g, f"Noto Color Emoji {sz}", 0, 0, (0, 0, 0), k)
        cr.restore()
    # 6 and 7, weighing it up like the hands do
    cx, cy = w / 2, h / 2
    bob = math.sin(now * 11)
    pop = 1 + 0.5 * (1 - ease_out(ts / 0.35))
    hue = (now * 0.8) % 1.0
    for i, (ch_, side) in enumerate((("6", -1), ("7", 1))):
        r, g_, b = colorsys.hsv_to_rgb((hue + i * 0.5) % 1, 0.8, 1)
        dy = bob * 70 * side
        x0 = cx + side * w * 0.17
        cr.save()
        cr.translate(x0, cy + dy - 40)
        cr.scale(pop, pop)
        cr.rotate(math.radians(-8 * side * bob))
        for dx, c in ((6, (1, 0.1, 0.3)), (-6, (0.1, 0.9, 1)), (0, (r, g_, b))):
            ctext(cr, ch_, "DejaVu Sans Bold 220", dx, 0, c, 0.9 * k if dx else k)
        cr.restore()
        cr.save()
        cr.translate(x0, cy + dy + 150)
        cr.rotate(math.radians(12 * side * bob))
        ctext(cr, "🤲", "Noto Color Emoji 90", 0, 0, (0, 0, 0), k)
        cr.restore()
    r, g_, b = colorsys.hsv_to_rgb(hue, 0.6, 1)
    shake = random.uniform(-4, 4)
    ctext(cr, "SIX SEVEN", "DejaVu Sans Bold 72", cx + shake, cy - 280 + shake, (r, g_, b), k)
    if ts > 0.6:
        z = 1 + 0.15 * math.sin(now * 14)
        cr.save()
        cr.translate(cx, cy + 300)
        cr.scale(z, z)
        ctext(cr, "💰 JACKPOT ×67 💰", "DejaVu Sans Bold 46", 0, 0, (1, 0.85, 0.2), k)
        cr.restore()
    # strobe
    if int(now * 12) % 6 == 0 and ts < 2.2:
        snap.append_color(rgba((1, 1, 1), 0.08 * k), R_(0, 0, w, h))


# ── the wrong finger: red scan, then ✂ (a cartoon doodle, no gore) ─────
DENY_S = 2.9
SNIP_AT = 1.35


def doodle(cr, ox, oy, sz, part="all", cut_x=None):
    """The outline: "base" = balls and the shaft up to cut_x, "tip" = the
    rest from cut_x on, "all" = the whole thing."""
    hh, x0, x1 = 0.42 * sz, ox - 1.15 * sz, ox + 1.55 * sz
    if part in ("all", "base"):
        for dy in (-0.5, 0.5):
            cr.new_sub_path()
            cr.arc(ox - 1.65 * sz, oy + dy * sz, 0.6 * sz, 0, TAU)
        xe = x1 if part == "all" else cut_x
        cr.move_to(x0, oy - hh)
        cr.line_to(xe, oy - hh)
        if part == "all":
            cr.arc(x1, oy, hh, -math.pi / 2, math.pi / 2)
        else:
            cr.line_to(xe, oy + hh)                   # the cut edge
        cr.line_to(x0, oy + hh)
    if part in ("all", "tip"):
        xs = cut_x if part == "tip" else None
        if part == "tip":
            cr.move_to(xs, oy + hh)
            cr.line_to(xs, oy - hh)
            cr.line_to(x1, oy - hh)
            cr.arc(x1, oy, hh, -math.pi / 2, math.pi / 2)
            cr.close_path()
        cr.move_to(x1 - 0.15 * sz, oy - hh)
        cr.curve_to(x1 - 0.35 * sz, oy - hh * 0.3, x1 - 0.35 * sz, oy + hh * 0.3, x1 - 0.15 * sz, oy + hh)


def _deny_draw(self, snap, now, w, h, t):
    RED = (1.0, 0.25, 0.3)
    k = min(ease_out(t / 0.25), 1 - ease_in((t - (DENY_S - 0.3)) / 0.3))
    if k <= 0:
        return
    pw, ph = min(w - 60, 640), min(h - 100, 420)
    px, py = (w - pw) / 2, (h - ph) / 2
    snap.append_color(rgba((0.1, 0, 0), 0.45 * k), R_(0, 0, w, h))
    panel = Gsk.RoundedRect()
    panel.init_from_rect(R_(px, py, pw, ph), 6)
    snap.save()
    snap.translate(P_(w / 2, h / 2))
    snap.scale(0.9 + 0.1 * k, 0.9 + 0.1 * k)
    snap.translate(P_(-w / 2, -h / 2))
    snap.append_outset_shadow(panel, rgba(RED, 0.5 * k), 0, 0, 0, 40)
    snap.append_color(rgba((0.06, 0.0, 0.01), 0.93 * k), R_(px, py, pw, ph))
    snap.append_color(rgba(RED, 0.18 * k), R_(px, py, pw, 40))
    snap.append_border(panel, [1.5] * 4, [rgba(RED, k)] * 4)
    self.put_text(snap, "d_t", "⚠ UNAUTHORIZED FINGER DETECTED", f"{self.MONO} Bold 15", px + 18, py + 9, RED, k,
                  split=2 if random.random() < 0.15 else 0)

    cx, cy = px + pw / 2, py + ph / 2 - 10
    sz = min(pw, ph) * 0.15
    ox, oy = cx - 0.1 * sz, cy
    cut_x = ox + 0.35 * sz
    cr = snap.append_cairo(R_(px, py + 40, pw, ph - 40))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_operator(cairo.OPERATOR_ADD)
    # grid
    cr.set_line_width(0.6)
    cr.set_source_rgba(*RED, 0.08 * k)
    for gx in range(int(pw // 24) + 1):
        cr.move_to(px + gx * 24, py + 40); cr.line_to(px + gx * 24, py + ph)
    for gy in range(int(ph // 24) + 1):
        cr.move_to(px, py + 40 + gy * 24); cr.line_to(px + pw, py + 40 + gy * 24)
    cr.stroke()

    def stroke_red(a=1.0):
        path = cr.copy_path()
        for width, al in ((8, 0.25), (2.6, 1.0)):
            cr.new_path()
            cr.append_path(path)
            cr.set_line_width(width)
            cr.set_source_rgba(*mix(RED, (1, 1, 1), 0.25), al * a * k)
            cr.stroke()

    scan = ease_out(clamp((t - 0.2) / 0.75))
    left, right = ox - 2.35 * sz, ox + 2.05 * sz
    if t < SNIP_AT:
        cr.save()
        cr.rectangle(left - 10, py, (right - left + 20) * scan, ph)
        cr.clip()
        doodle(cr, ox, oy, sz)
        stroke_red()
        cr.restore()
        if 0 < scan < 1:                                  # the red scan line
            sx = left + (right - left) * scan
            g = cairo.LinearGradient(sx - 50, 0, sx, 0)
            g.add_color_stop_rgba(0, *RED, 0)
            g.add_color_stop_rgba(1, *RED, 0.35 * k)
            cr.set_source(g)
            cr.rectangle(sx - 50, oy - 1.4 * sz, 50, 2.8 * sz)
            cr.fill()
            cr.set_source_rgba(1, 0.6, 0.6, k)
            cr.rectangle(sx - 1, oy - 1.4 * sz, 2, 2.8 * sz)
            cr.fill()
        # the scissors fly in and open / close
        if t > 0.95:
            f = ease_out((t - 0.95) / (SNIP_AT - 0.95))
            scx = cut_x + (1 - f) * pw * 0.6
            scy = oy - 0.95 * sz
            cr.save()
            cr.translate(scx, scy)
            cr.rotate(math.radians(90 + 10 * math.sin(now * 30)))
            ctext(cr, "✂️", f"Noto Color Emoji {int(sz * 0.9)}", 0, 0, (0, 0, 0), k)
            cr.restore()
    else:
        ts = t - SNIP_AT
        doodle(cr, ox, oy, sz, "base", cut_x)              # what stays
        stroke_red()
        # the tip falls away, turning
        cr.save()
        fall = 900 * ts * ts
        cr.translate(cut_x + 40 * ts, oy + fall)
        cr.rotate(ts * 2.8)
        cr.translate(-cut_x, -oy)
        doodle(cr, ox, oy, sz, "tip", cut_x)
        stroke_red(clamp(1 - ts / 1.1))
        cr.restore()
        # the snip: a flash and sparks at the cut
        if ts < 0.5:
            rnd = random.Random(7)
            for _ in range(40):
                a = rnd.uniform(0, TAU)
                v = rnd.uniform(80, 420)
                l = 1 - ts / 0.5
                x1, y1 = cut_x + math.cos(a) * v * ts, oy + math.sin(a) * v * ts + 200 * ts * ts
                cr.set_source_rgba(1, rnd.uniform(0.5, 0.9), 0.3, l)
                cr.set_line_width(2)
                cr.move_to(x1, y1)
                cr.line_to(x1 - math.cos(a) * 12, y1 - math.sin(a) * 12)
                cr.stroke()
            g = cairo.RadialGradient(cut_x, oy, 0, cut_x, oy, 120)
            g.add_color_stop_rgba(0, 1, 1, 1, 0.9 * (1 - ts / 0.5))
            g.add_color_stop_rgba(1, 1, 0.3, 0.3, 0)
            cr.set_source(g)
            cr.arc(cut_x, oy, 120, 0, TAU)
            cr.fill()
        cr.save()                                          # the scissors, closed, leave
        cr.translate(cut_x + ts * 500, oy - 0.95 * sz - ts * 200)
        cr.rotate(math.radians(90 + ts * 300))
        ctext(cr, "✂️", f"Noto Color Emoji {int(sz * 0.9)}", 0, 0, (0, 0, 0), clamp(1 - ts / 0.6) * k)
        cr.restore()

    # texts
    if t < 0.95:
        dots = "." * (int(now * 6) % 4)
        self.put_text(snap, f"d_s{dots}", f"SCANNING SUSPECT{dots}", f"{self.MONO} Bold 14", cx, py + ph - 70,
                      (1, 0.6, 0.6), k, center=True)
    elif t < SNIP_AT:
        self.put_text(snap, "d_c", "INITIATING COUNTERMEASURES", f"{self.MONO} Bold 14", cx, py + ph - 70,
                      (1, 0.6, 0.6), k if int(now * 8) % 2 else 0.4 * k, center=True)
    else:
        ts = t - SNIP_AT
        pop = 1 + 0.8 * (1 - ease_out(ts / 0.25))
        snap.save()
        snap.translate(P_(cx + 150, py + 90))
        snap.rotate(-12)
        snap.scale(pop, pop)
        self.put_text(snap, "d_snip", "✂ SNIP!", f"{self.MONO} Bold 34", 0, 0, (1, 0.85, 0.3), k, center=True,
                      split=3)
        snap.restore()
        self.put_text(snap, "d_r", "PRIVILEGES REVOKED", f"{self.MONO} Bold 22", cx, py + ph - 76, RED, k,
                      center=True, split=2 if random.random() < 0.3 else 0)
        self.put_text(snap, "d_r2", "TRY AGAIN WITH THE RIGHT FINGER", f"{self.MONO} 11", cx, py + ph - 42,
                      (1, 0.7, 0.7), 0.8 * k, center=True)
    snap.restore()
    if abs(t - SNIP_AT) < 0.06:
        snap.append_color(rgba((1, 0.9, 0.9), 0.5), R_(0, 0, w, h))


LockFX.DENY_S = DENY_S
LockFX.draw_deny = _deny_draw
LockFX.CASINO_S = CASINO_S
LockFX.draw_casino = _casino_draw
LockFX.draw_sixseven = _sixseven
LockFX.VERIFY_S = VERIFY_S
LockFX.draw_verify = _verify_draw
LockFX.draw_verify_text = _verify_text2



# ══ faster casino / SIX SEVEN: sprites drawn once, moved by the GPU ═══════
_SPRITES = {}


def _scale_of(widget):
    try:
        return widget.get_native().get_surface().get_scale()
    except (AttributeError, TypeError):
        return 2.0


def sprite(widget, key, w, h, draw):
    """A picture drawn once with cairo (at the screen's scale) and kept as a
    texture; every frame only moves / turns / scales it (GSK, on the GPU)."""
    sc = _scale_of(widget)
    k = (key, round(w), round(h), sc)
    tex = _SPRITES.get(k)
    if tex is None:
        W, H = max(1, math.ceil(w * sc)), max(1, math.ceil(h * sc))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
        surf.set_device_scale(sc, sc)
        cr = cairo.Context(surf)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        draw(cr)
        surf.flush()
        tex = Gdk.MemoryTexture.new(W, H, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                    GLib.Bytes.new(bytes(surf.get_data())), surf.get_stride())
        _SPRITES[k] = tex
    return tex


def put(snap, tex, cx, cy, w, h, rot=0.0, sx=1.0, sy=1.0, alpha=1.0):
    """Draw a sprite centred at cx, cy (rot in degrees)."""
    snap.save()
    snap.translate(P_(cx, cy))
    if rot:
        snap.rotate(rot)
    if sx != 1 or sy != 1:
        snap.scale(sx, sy)
    if alpha < 1:
        snap.push_opacity(max(0.0, alpha))
    snap.append_texture(tex, R_(-w / 2, -h / 2, w, h))
    if alpha < 1:
        snap.pop()
    snap.restore()


def glyph(self, snap, g, size, cx, cy, rot=0.0, scale=1.0, alpha=1.0, col=(1, 1, 1), font=None):
    """Text / an emoji centred, through GTK's glyph cache (layouts are kept)."""
    font = font or f"Noto Color Emoji {size}"
    lay = self.text(("gl", g, font), g, font)
    lw, lh = lay.get_pixel_size()
    snap.save()
    snap.translate(P_(cx, cy))
    if rot:
        snap.rotate(rot)
    if scale != 1:
        snap.scale(scale, scale)
    if alpha < 1:
        snap.push_opacity(max(0.0, alpha))
    snap.translate(P_(-lw / 2, -lh / 2))
    snap.append_layout(lay, rgba(col, 1))
    if alpha < 1:
        snap.pop()
    snap.restore()


def _bulb(on):
    def d(cr):
        g = cairo.RadialGradient(8, 8, 0, 8, 8, 8)
        if on:
            g.add_color_stop_rgba(0, 1, 1, 0.8, 1)
            g.add_color_stop_rgba(0.45, 1, 0.8, 0.25, 1)
            g.add_color_stop_rgba(1, 1, 0.6, 0.1, 0)
        else:
            g.add_color_stop_rgba(0, 0.6, 0.45, 0.2, 0.6)
            g.add_color_stop_rgba(0.45, 0.4, 0.3, 0.1, 0.4)
            g.add_color_stop_rgba(1, 0.3, 0.2, 0.1, 0)
        cr.set_source(g)
        cr.arc(8, 8, 8, 0, TAU)
        cr.fill()
    return d


def _ball(cr):
    g = cairo.RadialGradient(4, 4, 0, 6, 6, 6)
    g.add_color_stop_rgb(0, 1, 1, 1)
    g.add_color_stop_rgb(1, 0.6, 0.6, 0.65)
    cr.set_source(g)
    cr.arc(6, 6, 5.5, 0, TAU)
    cr.fill()


def _perimeter(x, y, w, h, f, inset=0):
    per = 2 * (w + h)
    d = (f % 1.0) * per
    if d < w:
        return x + d, y + inset
    if d < w + h:
        return x + w - inset, y + d - w
    if d < 2 * w + h:
        return x + w - (d - w - h), y + h - inset
    return x + inset, y + h - (d - 2 * w - h)


def _g_slot(self, snap, x, y, w, h, t, now):
    rw, rh = (w - 60) / 3, h - 90

    def body(cr):
        rrect(cr, 0, 0, w, h, 14)
        g = cairo.LinearGradient(0, 0, 0, h)
        g.add_color_stop_rgb(0, 0.55, 0.05, 0.1)
        g.add_color_stop_rgb(1, 0.25, 0.0, 0.05)
        cr.set_source(g)
        cr.fill()
        ctext(cr, "★ SLOT 67 ★", "DejaVu Sans Bold 16", w / 2, 20, (1, 0.85, 0.3))
        for r in range(3):
            rrect(cr, 20 + r * (rw + 10), 40, rw, rh, 8)
            cr.set_source_rgb(0.97, 0.95, 0.9)
            cr.fill()
    put(snap, sprite(self, "slot-body", w, h, body), x + w / 2, y + h / 2, w, h)
    sym_h = rh / 3
    size = int(sym_h * 0.45)
    for r in range(3):
        rx, ry = x + 20 + r * (rw + 10), y + 40
        stop = 1.1 + r * 0.55
        target = SLOT_SYMS.index(SLOT_STOP[r]) + len(SLOT_SYMS) * 6
        if t < stop:
            pos = target - (1 - ease_out(clamp(t / stop))) * len(SLOT_SYMS) * 5
        else:
            pos = target - 0.12 * math.exp(-(t - stop) * 14) * math.sin((t - stop) * 40)
        snap.push_clip(R_(rx, ry, rw, rh))
        base = math.floor(pos)
        for k in range(-2, 3):
            idx = (base + k) % len(SLOT_SYMS)
            sy = ry + rh / 2 + (k - (pos - base)) * sym_h
            glyph(self, snap, SLOT_SYMS[idx], size, rx + rw / 2, sy, alpha=0.55 if t < stop else 1.0,
                  scale=1.0 if t >= stop else 1.0 + 0.15)
        snap.append_linear_gradient(R_(rx, ry, rw, rh), P_(0, ry), P_(0, ry + rh),
                                    stops((0, rgba((0, 0, 0), 0.55)), (0.3, rgba((0, 0, 0), 0)),
                                          (0.7, rgba((0, 0, 0), 0)), (1, rgba((0, 0, 0), 0.55))))
        snap.pop()
    snap.append_color(rgba((1, 0.2, 0.3), 0.9), R_(x + 12, y + 40 + rh / 2 - 1.5, w - 24, 3))
    if t > 2.3:
        glyph(self, snap, "6 · 7 · 🤲  WIN!", 0, x + w / 2, y + h - 24, font="DejaVu Sans Bold 18",
              col=(1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))
    on, off = sprite(self, "bulb1", 16, 16, _bulb(True)), sprite(self, "bulb0", 16, 16, _bulb(False))
    for i in range(22):
        bx, by = _perimeter(x, y, w, h, i / 22)
        put(snap, on if (i + int(now * 10)) % 3 == 0 else off, bx, by, 12, 12)


def _g_roulette(self, snap, x, y, w, h, t, now):
    cx, cy, R = x + w / 2, y + h / 2 + 8, min(w, h) * 0.42
    n = len(ROULETTE)
    step = TAU / n
    i7 = ROULETTE.index(7)
    T = 2.9
    p = ease_out(clamp(t / T))
    rot = (-math.pi / 2 - i7 * step - step / 2) + (1 - p) * 5 * TAU
    S = R * 2.2

    def rim(cr):
        cr.set_source_rgb(0.35, 0.2, 0.08)
        cr.arc(S / 2, S / 2, R * 1.08, 0, TAU)
        cr.fill()

    def wheel(cr):
        c = S / 2
        for i, num in enumerate(ROULETTE):
            a0 = i * step
            col = (0.1, 0.6, 0.2) if num == 0 else ((0.8, 0.08, 0.1) if num in REDS else (0.08, 0.08, 0.08))
            cr.move_to(c, c)
            cr.arc(c, c, R, a0, a0 + step)
            cr.close_path()
            cr.set_source_rgb(*col)
            cr.fill()
            am = a0 + step / 2
            cr.save()
            cr.translate(c + math.cos(am) * R * 0.86, c + math.sin(am) * R * 0.86)
            cr.rotate(am + math.pi / 2)
            ctext(cr, str(num), "DejaVu Sans Bold 7", 0, 0, (1, 1, 1))
            cr.restore()
        cr.set_source_rgb(0.75, 0.6, 0.2)
        cr.arc(c, c, R * 0.62, 0, TAU)
        cr.fill()
        cr.set_source_rgb(0.3, 0.15, 0.05)
        cr.arc(c, c, R * 0.5, 0, TAU)
        cr.fill()
        cr.set_source_rgb(0.9, 0.8, 0.4)
        cr.set_line_width(3)
        for k in range(4):
            a = k * math.pi / 2
            cr.move_to(c, c)
            cr.line_to(c + math.cos(a) * R * 0.45, c + math.sin(a) * R * 0.45)
            cr.stroke()
    put(snap, sprite(self, "roul-rim", S, S, rim), cx, cy, S, S)
    put(snap, sprite(self, "roul-wheel", S, S, wheel), cx, cy, S, S, rot=math.degrees(rot))
    pb = ease_out(clamp(t / (T + 0.2)))
    ba = -math.pi / 2 - (1 - pb) * 8 * TAU
    br = R * (1.0 - 0.2 * ease_in(clamp((t - 1.6) / 1.4)))
    if t > T:
        ba, br = rot + i7 * step + step / 2, R * 0.8
    put(snap, sprite(self, "ball", 12, 12, _ball), cx + math.cos(ba) * br, cy + math.sin(ba) * br, 11, 11)
    glyph(self, snap, "ROULETTE", 0, cx, y + 10, font="DejaVu Sans Bold 13", col=(1, 0.85, 0.3))
    if t > T + 0.1:
        glyph(self, snap, "7 RED — WIN ×35", 0, cx, y + h - 12, font="DejaVu Sans Bold 14",
              col=(1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))


def _g_wheel(self, snap, x, y, w, h, t, now):
    cx, cy, R = x + w / 2, y + h / 2 + 10, min(w, h) * 0.4
    n = len(WHEEL)
    step = TAU / n
    T = 3.2
    p = ease_out(clamp(t / T))
    rot = (-math.pi / 2 - step / 2) + (1 - p) * 6 * TAU
    S = R * 2.3

    def wheel(cr):
        c = S / 2
        for i, (lab, col) in enumerate(WHEEL):
            a0 = i * step
            cr.move_to(c, c)
            cr.arc(c, c, R, a0, a0 + step)
            cr.close_path()
            cr.set_source_rgb(*col)
            cr.fill_preserve()
            cr.set_source_rgb(1, 1, 1)
            cr.set_line_width(2)
            cr.stroke()
            am = a0 + step / 2
            cr.save()
            cr.translate(c + math.cos(am) * R * 0.62, c + math.sin(am) * R * 0.62)
            cr.rotate(am)
            ctext(cr, lab, "DejaVu Sans Bold 10", 0, 0, (1, 1, 1))
            cr.restore()
        cr.set_source_rgb(1, 0.85, 0.3)
        cr.arc(c, c, R * 0.14, 0, TAU)
        cr.fill()
        for i in range(16):
            a = i * TAU / 16
            cr.set_source_rgb(1, 1, 0.7)
            cr.arc(c + math.cos(a) * R * 1.04, c + math.sin(a) * R * 1.04, 3, 0, TAU)
            cr.fill()

    def pointer(cr):
        cr.set_source_rgb(1, 0.25, 0.3)
        cr.move_to(0, 0)
        cr.line_to(24, 0)
        cr.line_to(12, 22)
        cr.close_path()
        cr.fill()
    put(snap, sprite(self, "fw-wheel", S, S, wheel), cx, cy, S, S, rot=math.degrees(rot))
    put(snap, sprite(self, "fw-ptr", 24, 22, pointer), cx, cy - R - 5, 24, 22)
    glyph(self, snap, "SPIN TO WIN", 0, cx, y + 8, font="DejaVu Sans Bold 13", col=(1, 0.85, 0.3))
    if t > T:
        glyph(self, snap, "67!!!", 0, cx, y + h - 12, font="DejaVu Sans Bold 16",
              col=(1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))


def _card_sprite(self, rank, suit, face, cw, ch):
    def d(cr):
        card(cr, 0, 0, cw, ch, rank, suit, 1.0 if face else 0.0)
    return sprite(self, ("card", rank, suit, face), cw, ch, d)


def _put_card(self, snap, cx, cy, cw, ch, rank, suit, flip):
    sx = abs(math.cos(clamp(flip) * math.pi))
    put(snap, _card_sprite(self, rank, suit, flip >= 0.5, cw, ch), cx, cy, cw, ch, sx=max(0.02, sx))


def _table_sprite(self, w, h, title):
    def d(cr):
        _c_table(cr, 3, 3, w - 6, h - 6, title)
    return sprite(self, ("table", title), w, h, d)


def _g_blackjack(self, snap, x, y, w, h, t, now):
    put(snap, _table_sprite(self, w, h, "BLACKJACK"), x + w / 2, y + h / 2, w, h)
    cw, ch = 48, 68
    dealer = [("K", "♣", 0.25, 0.4), ("9", "♣", 0.55, 2.4)]
    player = [("6", "♥", 0.4, 0.55), ("7", "♠", 0.7, 0.85), ("8", "♦", 1.6, 1.75)]
    glyph(self, snap, "DEALER", 0, x + 40, y + 46, font="DejaVu Sans Bold 9", col=(0.8, 0.8, 0.8))
    glyph(self, snap, "YOU", 0, x + 40, y + h - 58, font="DejaVu Sans Bold 9", col=(0.8, 0.8, 0.8))
    for cards, cy0 in ((dealer, y + 36), (player, y + h - 92)):
        for i, (rk, su, deal, face) in enumerate(cards):
            if t < deal:
                continue
            fly = ease_out((t - deal) / 0.25)
            tx, sx0, sy0 = x + 74 + i * (cw + 8), x + w - 30, y - 20
            _put_card(self, snap, sx0 + (tx - sx0) * fly + cw / 2, sy0 + (cy0 - sy0) * fly + ch / 2, cw, ch,
                      rk, su, clamp((t - face) / 0.2))
    if t > 1.8:
        glyph(self, snap, "6 + 7 + 8 = 21", 0, x + w * 0.7, y + h - 58, font="DejaVu Sans Bold 13")
    if t > 2.6:
        glyph(self, snap, "BLACKJACK! YOU WIN", 0, x + w / 2, y + h / 2 + 2, font="DejaVu Sans Bold 15",
              col=(1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))


def _g_poker(self, snap, x, y, w, h, t, now):
    put(snap, _table_sprite(self, w, h, "TEXAS HOLD'EM"), x + w / 2, y + h / 2, w, h)
    hand = [("10", "♠"), ("J", "♠"), ("Q", "♠"), ("K", "♠"), ("A", "♠")]
    cw, ch = 50, 72
    total = 5 * cw + 40
    for i, (rk, su) in enumerate(hand):
        deal = 0.2 + i * 0.12
        if t < deal:
            continue
        fly = ease_out((t - deal) / 0.3)
        tx = x + (w - total) / 2 + i * (cw + 10)
        ty = y + h / 2 - ch / 2 + 4 - (8 * math.sin(now * 6 + i) if t > 2.3 else 0)
        _put_card(self, snap, x + w / 2 + (tx - x - w / 2) * fly + cw / 2, ty + ch / 2, cw, ch, rk, su,
                  clamp((t - (1.0 + i * 0.25)) / 0.2))
    if t > 2.3:
        glyph(self, snap, "ROYAL FLUSH", 0, x + w / 2, y + h - 18, font="DejaVu Sans Bold 16",
              col=(1, 0.9, 0.3) if int(now * 8) % 2 else (1, 1, 1))


def _casino_draw_gpu(self, snap, now, w, h):
    t = now - self.t0
    k_in = ease_out(t / 0.3)
    k_out = 1 - ease_in((t - (CASINO_S - 0.25)) / 0.25)
    k = min(k_in, k_out)
    if k <= 0:
        return
    snap.append_color(rgba((0.02, 0, 0.03), 0.7 * k), R_(0, 0, w, h))
    pw, ph = min(w - 40, 1240), min(h - 60, 700)
    px, py = (w - pw) / 2, (h - ph) / 2
    gold = (1, 0.8, 0.25)
    panel = Gsk.RoundedRect()
    panel.init_from_rect(R_(px, py, pw, ph), 16)
    snap.save()
    snap.translate(P_(w / 2, h / 2))
    sc = 0.85 + 0.15 * k
    snap.scale(sc, sc)
    snap.translate(P_(-w / 2, -h / 2))
    snap.push_opacity(k)
    snap.append_outset_shadow(panel, rgba((1, 0.3, 0.8), 0.5), 0, 0, 0, 50)
    snap.push_rounded_clip(panel)
    snap.append_linear_gradient(R_(px, py, pw, ph), P_(px, py), P_(px, py + ph),
                                stops((0, rgba((0.18, 0.02, 0.12), 0.97)), (1, rgba((0.05, 0.0, 0.08), 0.97))))
    glyph(self, snap, "♠ ♥  WINSHELL CASINO ROYALE  ♦ ♣", 0, px + pw / 2, py + 30,
          font="DejaVu Sans Bold 24", col=gold)
    glyph(self, snap, "BONUS ROUND · HOUSE ALWAYS LOSES", 0, px + pw / 2, py + 58,
          font="DejaVu Sans Mono Bold 11", col=(1, 0.6, 0.9))
    gx, gy, gw, gh = px + 20, py + 80, pw - 40, ph - 100
    col_w, top_h = (gw - 40) / 3, gh * 0.56
    _g_slot(self, snap, gx, gy, col_w, top_h, t, now)
    _g_roulette(self, snap, gx + col_w + 20, gy, col_w, top_h, t, now)
    _g_wheel(self, snap, gx + 2 * (col_w + 20), gy, col_w, top_h, t, now)
    bh = gh - top_h - 20
    _g_blackjack(self, snap, gx, gy + top_h + 20, gw / 2 - 10, bh, t, now)
    _g_poker(self, snap, gx + gw / 2 + 10, gy + top_h + 20, gw / 2 - 10, bh, t, now)
    on, off = sprite(self, "bulb1", 16, 16, _bulb(True)), sprite(self, "bulb0", 16, 16, _bulb(False))
    for i in range(64):
        bx, by = _perimeter(px, py, pw, ph, i / 64, inset=6)
        put(snap, on if (i + int(now * 14)) % 4 < 2 else off, bx, by, 13, 13)
    snap.pop()
    snap.append_border(panel, [3] * 4, [rgba(gold, 1)] * 4)
    snap.pop()
    snap.restore()
    ts = t - SIXSEVEN_AT
    if ts > 0:
        self.draw_sixseven(snap, now, w, h, ts, k_out)


def _sixseven_gpu(self, snap, now, w, h, ts, k_out):
    k = ease_out(ts / 0.25) * k_out
    snap.append_color(rgba((0.05, 0, 0.08), 0.75 * k), R_(0, 0, w, h))
    if getattr(self, "_rain_t", None) != self.t0:
        rnd = random.Random()
        self._rain_t = self.t0
        self._rain = [(rnd.uniform(0, 1), rnd.uniform(-1.2, 0), rnd.uniform(0.5, 1.2), rnd.choice("🪙💰💵🤑💎🎰🤲"),
                       rnd.choice((24, 36, 48)), rnd.uniform(-400, 400)) for _ in range(140)]
    snap.push_opacity(k)
    for fx_, fy, sp, g, sz, rot in self._rain:
        yy = (fy + ts * sp) * h * 1.2
        if -60 < yy < h + 60:
            glyph(self, snap, g, sz, fx_ * w, yy, rot=rot * ts)
    cx, cy = w / 2, h / 2
    bob = math.sin(now * 11)
    pop = 1 + 0.5 * (1 - ease_out(ts / 0.35))
    hue = (now * 0.8) % 1.0
    for i, (ch_, side) in enumerate((("6", -1), ("7", 1))):
        c = colorsys.hsv_to_rgb((hue + i * 0.5) % 1, 0.8, 1)
        dy = bob * 70 * side
        x0 = cx + side * w * 0.17
        for dx, cc in ((6, (1, 0.1, 0.3)), (-6, (0.1, 0.9, 1)), (0, c)):
            glyph(self, snap, ch_, 0, x0 + dx, cy + dy - 40, rot=-8 * side * bob, scale=pop,
                  font="DejaVu Sans Bold 220", col=cc, alpha=0.85 if dx else 1.0)
        glyph(self, snap, "🤲", 90, x0, cy + dy + 150, rot=12 * side * bob)
    c = colorsys.hsv_to_rgb(hue, 0.6, 1)
    shake = random.uniform(-4, 4)
    glyph(self, snap, "SIX SEVEN", 0, cx + shake, cy - 280 + shake, font="DejaVu Sans Bold 72", col=c)
    if ts > 0.6:
        glyph(self, snap, "💰 JACKPOT ×67 💰", 0, cx, cy + 300, scale=1 + 0.15 * math.sin(now * 14),
              font="DejaVu Sans Bold 46", col=(1, 0.85, 0.2))
    snap.pop()
    if int(now * 12) % 6 == 0 and ts < 2.2:
        snap.append_color(rgba((1, 1, 1), 0.08 * k), R_(0, 0, w, h))


# ══ the long, thorough anatomy scan (7 s) ══════════════════════════════════
AN_PHASES = ((0.00, "SCANNING LOWER REGION"), (0.10, "TARGET ACQUIRED"), (0.16, "TRACING OUTLINE"),
             (0.30, "STRUCTURAL SCAN"), (0.45, "THERMAL ANALYSIS"), (0.60, "SAMPLING"),
             (0.75, "MEASURING"), (0.88, "VERDICT"))


def _an_phase(p):
    name, start, end = AN_PHASES[0][1], 0.0, 1.0
    for i, (a, n) in enumerate(AN_PHASES):
        if p >= a:
            name, start = n, a
            end = AN_PHASES[i + 1][0] if i + 1 < len(AN_PHASES) else 1.0
    return name, clamp((p - start) / (end - start))


def _an_geo(x, y, w, h):
    cx, cy = x + w / 2, y + h / 2 - 6
    sz = min(w, h) * 0.15
    return cx - 0.1 * sz, cy, sz


def _v_anatomy_long(self, cr, x, y, w, h, p, now, G, C, A):
    name, q = _an_phase(p)
    ox, oy, sz = _an_geo(x, y, w, h)
    left, right = ox - 2.35 * sz, ox + 2.05 * sz
    top, bot = oy - 1.2 * sz, oy + 1.2 * sz
    if name == "SCANNING LOWER REGION":
        cx, cy, R = x + w / 2, y + h / 2, min(w, h) * 0.38
        cr.set_line_width(1)
        for k in range(1, 5):
            cr.set_source_rgba(*G, 0.25)
            cr.arc(cx, cy, R * k / 4, 0, TAU)
            cr.stroke()
        head = now * 4
        for i in range(16):
            f = i / 16
            cr.set_source_rgba(*G, (1 - f) * 0.35)
            cr.move_to(cx, cy)
            cr.arc(cx, cy, R, head - f * 1.2 - 0.08, head - f * 1.2)
            cr.close_path()
            cr.fill()
        return
    # the target box closing in, then staying
    shrink = 1 - ease_out(q) if name == "TARGET ACQUIRED" else 0
    bx0, by0 = left - 14 - shrink * 120, top - 14 - shrink * 90
    bx1, by1 = right + 14 + shrink * 120, bot + 14 + shrink * 90
    cr.set_source_rgba(*A, 0.9)
    cr.set_line_width(2)
    L = 18
    for sx, sy, X0, Y0 in ((1, 1, bx0, by0), (-1, 1, bx1, by0), (1, -1, bx0, by1), (-1, -1, bx1, by1)):
        cr.move_to(X0 + sx * L, Y0); cr.line_to(X0, Y0); cr.line_to(X0, Y0 + sy * L)
    cr.stroke()
    if name == "TARGET ACQUIRED":
        return

    def outline(a=1.0, col=None):
        col = col or mix(G, (1, 1, 1), 0.3)
        path = cr.copy_path()
        for width, al in ((7, 0.25), (2.4, 1.0)):
            cr.new_path()
            cr.append_path(path)
            cr.set_line_width(width)
            cr.set_source_rgba(*col, al * a)
            cr.stroke()

    reveal = ease_out(q) if name == "TRACING OUTLINE" else 1.0
    # thermal fill first (under the outline)
    if name in ("THERMAL ANALYSIS",) or (name in ("SAMPLING", "MEASURING", "VERDICT")):
        heat_a = ease_out(q) if name == "THERMAL ANALYSIS" else 0.35
        cr.save()
        doodle(cr, ox, oy, sz)
        cr.clip()
        cr.set_operator(cairo.OPERATOR_OVER)
        for i in range(24):
            f = i / 24
            xx = left + (right - left) * f
            v = 0.5 + 0.5 * math.sin(f * 9 - now * 5) * math.cos(f * 4 + now * 2)
            r, g, b = colorsys.hsv_to_rgb(0.66 - 0.66 * v, 1, 1)
            cr.set_source_rgba(r, g, b, 0.55 * heat_a)
            cr.rectangle(xx, top, (right - left) / 24 + 1, bot - top)
            cr.fill()
        cr.set_operator(cairo.OPERATOR_ADD)
        cr.restore()
    cr.save()
    cr.rectangle(left - 10, y, (right - left + 20) * reveal, h)
    cr.clip()
    doodle(cr, ox, oy, sz)
    outline()
    cr.restore()
    if name == "TRACING OUTLINE" and q < 1:
        _scanline_v(cr, left + (right - left) * reveal, top, bot, G)
    if name == "STRUCTURAL SCAN":
        # pass 1: down, pass 2: across, pass 3: down again (faster)
        n, f = divmod(q * 3, 1)
        if n == 0 or n == 2:
            yy = top + (bot - top) * (f if n == 0 else 1 - f)
            g = cairo.LinearGradient(0, yy - 40, 0, yy)
            g.add_color_stop_rgba(0, *C, 0)
            g.add_color_stop_rgba(1, *C, 0.3)
            cr.set_source(g)
            cr.rectangle(left - 20, yy - 40, right - left + 40, 40)
            cr.fill()
            cr.set_source_rgba(*C, 1)
            cr.rectangle(left - 20, yy - 1, right - left + 40, 2)
            cr.fill()
        else:
            _scanline_v(cr, left + (right - left) * f, top, bot, C)
        # contour echoes
        for e in range(1, 4):
            cr.save()
            cr.translate(ox, oy)
            s_ = 1 + 0.06 * e * (0.5 + 0.5 * math.sin(now * 4 - e))
            cr.scale(s_, s_)
            cr.translate(-ox, -oy)
            doodle(cr, ox, oy, sz)
            cr.restore()
            cr.set_line_width(1)
            cr.set_source_rgba(*C, 0.25 / e)
            cr.stroke()
    if name == "SAMPLING":
        # a lens moving along it, twelve samples
        f = q * 12
        i = int(f)
        pts = [(ox - 1.65 * sz, oy - 0.5 * sz), (ox - 1.65 * sz, oy + 0.5 * sz)] + \
              [(ox - 1.0 * sz + j * 0.3 * sz, oy) for j in range(10)]
        lx, ly = pts[min(i, 11)]
        if i + 1 < 12:
            nx, ny = pts[i + 1]
            e = ease_out(f - i)
            lx, ly = lx + (nx - lx) * e, ly + (ny - ly) * e
        for j in range(min(i, 12)):
            px_, py_ = pts[j]
            cr.set_source_rgba(*A, 0.9)
            cr.rectangle(px_ - 3, py_ - 3, 6, 6)
            cr.fill()
        cr.set_line_width(2)
        cr.set_source_rgba(*A, 1)
        cr.arc(lx, ly, 34, 0, TAU)
        cr.stroke()
        cr.move_to(lx + 24, ly + 24)
        cr.line_to(lx + 44, ly + 44)
        cr.stroke()
        cr.save()
        cr.arc(lx, ly, 33, 0, TAU)
        cr.clip()
        cr.set_line_width(0.6)
        cr.set_source_rgba(*A, 0.5)
        for gg in range(-4, 5):
            cr.move_to(lx + gg * 8, ly - 34); cr.line_to(lx + gg * 8, ly + 34)
            cr.move_to(lx - 34, ly + gg * 8); cr.line_to(lx + 34, ly + gg * 8)
        cr.stroke()
        cr.restore()
        self._an_sample = min(12, i + 1)
    if name in ("MEASURING", "VERDICT"):
        mq = ease_out(q) if name == "MEASURING" else 1
        yy = oy + 1.3 * sz
        xa, xb = ox - 1.15 * sz, ox + 1.97 * sz
        cr.set_line_width(1.4)
        cr.set_source_rgba(*A, 0.9)
        cr.move_to(xa, yy); cr.line_to(xa + (xb - xa) * mq, yy)
        for xe, d in ((xa, 1), (xa + (xb - xa) * mq, -1)):
            cr.move_to(xe, yy - 6); cr.line_to(xe, yy + 6)
        cr.stroke()
        # girth: an ellipse round the shaft
        gx = ox + 0.4 * sz
        cr.save()
        cr.translate(gx, oy)
        cr.scale(0.25, 1)
        cr.arc(0, 0, 0.52 * sz, -math.pi / 2, -math.pi / 2 + TAU * mq)
        cr.restore()
        cr.set_source_rgba(*C, 0.9)
        cr.stroke()
        # the balls: diameter lines
        for dy in (-0.5, 0.5):
            cx_ = ox - 1.65 * sz
            cr.set_source_rgba(*C, 0.8)
            cr.move_to(cx_ - 0.6 * sz * mq, oy + dy * sz)
            cr.line_to(cx_ + 0.6 * sz * mq, oy + dy * sz)
            cr.stroke()


def _scanline_v(cr, xx, top, bot, col):
    g = cairo.LinearGradient(xx - 50, 0, xx, 0)
    g.add_color_stop_rgba(0, *col, 0)
    g.add_color_stop_rgba(1, *col, 0.35)
    cr.set_source(g)
    cr.rectangle(xx - 50, top, 50, bot - top)
    cr.fill()
    cr.set_source_rgba(*col, 1)
    cr.rectangle(xx - 1, top, 2, bot - top)
    cr.fill()


def _anatomy_text_long(self, snap, now, w, h, t):
    a, b = VERIFY_STEPS[4][0], VERIFY_STEPS[4][1]
    if not a <= t < b:
        return
    p = (t - a) / (b - a)
    name, q = _an_phase(p)
    pw, ph = min(w - 60, 1080), min(h - 100, 580)
    px, py = (w - pw) / 2, (h - ph) / 2
    vx, vy, vw, vh = px + 20, py + 56, pw * 0.47, ph - 56 - 64
    ox, oy, sz = _an_geo(vx, vy, vw, vh)
    cx = vx + vw / 2
    AMB, RED, WHITE = (1, 0.75, 0.25), (1, 0.3, 0.35), (1, 1, 1)
    font = f"{self.MONO} Bold 13"
    dots = "." * (int(now * 6) % 4)
    sub = {"SCANNING LOWER REGION": f"SCANNING LOWER REGION{dots}",
           "TARGET ACQUIRED": "◎ TARGET ACQUIRED",
           "TRACING OUTLINE": f"TRACING OUTLINE {int(q * 100):3d}%",
           "STRUCTURAL SCAN": f"STRUCTURAL SCAN PASS {min(3, int(q * 3) + 1)}/3",
           "THERMAL ANALYSIS": f"THERMAL ANALYSIS · CORE {36.6 + 30 * q:4.1f}°C",
           "SAMPLING": f"SAMPLING {getattr(self, '_an_sample', 1):2d}/12",
           "MEASURING": "MEASURING",
           "VERDICT": "VERDICT"}[name]
    self.put_text(snap, f"an_s_{sub}", sub, font, cx, vy + vh - 66, AMB, 1.0, center=True)
    if p > 0.16:
        self.put_text(snap, "an3", "PENIS DETECTED", f"{self.MONO} Bold 15", cx, vy + 30,
                      RED, 1.0 if int(now * 4) % 2 else 0.5, center=True)
    if name in ("MEASURING", "VERDICT"):
        rnd = random.Random(int(now * 25))
        done = name == "VERDICT" or q > 0.8
        length = "67.0 cm" if done else f"{rnd.uniform(10, 99):4.1f} cm"
        girth = "6.7 cm" if done else f"{rnd.uniform(1, 9):3.1f} cm"
        self.put_text(snap, f"an_l{length}", f"LENGTH {length}", f"{self.MONO} Bold 11", ox + 0.4 * sz,
                      oy + 1.3 * sz + 8, AMB, 1.0, center=True)
        self.put_text(snap, f"an_g{girth}", f"GIRTH {girth}", f"{self.MONO} Bold 11", ox + 0.4 * sz,
                      oy - 1.3 * sz - 22, (0.4, 0.85, 1), 1.0, center=True)
        self.put_text(snap, "an_b", "BALLS 2/2 ✓", f"{self.MONO} Bold 11", ox - 1.65 * sz,
                      oy + 1.15 * sz + 26, (0.4, 0.85, 1), 1.0, center=True)
    if name == "VERDICT":
        sk = ease_out(q / 0.25)
        sc = 2.2 - 1.2 * sk
        snap.save()
        snap.translate(P_(cx, oy))
        snap.rotate(-10)
        snap.scale(sc, sc)
        snap.push_opacity(sk)
        box = Gsk.RoundedRect()
        box.init_from_rect(R_(-190, -44, 380, 88), 8)
        snap.append_color(rgba((0, 0, 0), 0.6), R_(-190, -44, 380, 88))
        snap.append_border(box, [4] * 4, [rgba(AMB, 1)] * 4)
        snap.append_outset_shadow(box, rgba(AMB, 0.5), 0, 0, 0, 24)
        self.put_text(snap, "an_v1", "LEGENDARY", f"{self.MONO} Bold 34", 0, -38, AMB, 1.0, center=True, split=2)
        self.put_text(snap, "an_v2", "★★★★★  CLASSIFIED", f"{self.MONO} Bold 14", 0, 10, WHITE, 1.0, center=True)
        snap.pop()
        snap.restore()


def _verify_text3(self, snap, now, w, h):
    _verify_text(self, snap, now, w, h)
    _anatomy_text_long(self, snap, now, w, h, now - self.t0)


_v_anatomy = _v_anatomy_long          # _verify_draw looks it up by name at draw time
LockFX.draw_casino = _casino_draw_gpu
LockFX.draw_sixseven = _sixseven_gpu
LockFX.draw_verify_text = _verify_text3
LockFX.VERIFY_S = VERIFY_S
