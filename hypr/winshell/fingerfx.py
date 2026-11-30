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


def rgba(c, a):
    col = Gdk.RGBA()
    col.red, col.green, col.blue, col.alpha = c[0], c[1], c[2], clamp(a)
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
        self.layouts = {}
        self.add_tick_callback(lambda *_: (self.queue_draw(), True)[1])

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

    def do_snapshot(self, snap):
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
            sp = math.hypot(nd[2], nd[3])
            if sp > 0.02 and not boom:                  # settle back to a drift
                nd[2] *= math.exp(-1.6 * dt)
                nd[3] *= math.exp(-1.6 * dt)
            nd[0] = (nd[0] + nd[2] * dt) % 1.0
            nd[1] = (nd[1] + nd[3] * dt) % 1.0
        pts = [(nd[0] * w, nd[1] * h, nd[4]) for nd in self.nodes]
        D = min(w, h) * 0.15
        D2 = D * D
        for i in range(len(pts)):
            x1, y1, _s = pts[i]
            for j in range(i + 1, len(pts)):
                x2, y2, _s2 = pts[j]
                ddx, ddy = x2 - x1, y2 - y1
                d2 = ddx * ddx + ddy * ddy
                if d2 < D2:
                    a = (1 - math.sqrt(d2) / D) * 0.42
                    self.line(snap, x1, y1, x2, y2, rgba(col, a), 1.0)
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
