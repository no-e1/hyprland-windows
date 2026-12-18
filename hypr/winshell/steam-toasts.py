#!/usr/bin/env python3
"""Steam's notifications ("… is now playing", messages, achievements) above
the taskbar, where winshell's own notifications are.

Steam draws them as override-redirect X11 windows (XWayland) at the very
bottom right of the screen – into the taskbar – and ignores _NET_WORKAREA.
Override-redirect windows place themselves: moved by Hyprland they were drawn
in one place and took clicks in another. So this moves them the way Steam
itself would, on the X11 side (XMoveWindow) – picture and clicks stay
together (see Toasts for how Steam's own animation is kept smooth).

Also lets Steam's own title bar move its window: dragged by it, Steam asks
the window manager for the move (_NET_WM_MOVERESIZE, a client message to the
root window), which Hyprland 0.57 drops. Seen here, hyprland.lua SteamMove
makes the window follow the pointer until the mouse button is up (Drag).

Runs for the whole session (hyprland.lua autostart). Every toast it sees is
noted in $XDG_RUNTIME_DIR/steam-toasts.log (name, class, place, size).
"""
import ctypes
import ctypes.util
import json
import os
import select
import subprocess
import sys
import time

GAP_BOTTOM, GAP_RIGHT = 8, 12         # logical px, like swaync/style.css pop-ups
MAX_H = 400                            # physical px: a notification, not a window

LOG = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "steam-toasts.log")

x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p
x.XOpenDisplay.argtypes = [ctypes.c_char_p]
x.XDefaultRootWindow.restype = ctypes.c_ulong
x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
x.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
x.XMoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int]
x.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
x.XFlush.argtypes = [ctypes.c_void_p]
x.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
x.XFree.argtypes = [ctypes.c_void_p]
x.XSetErrorHandler.argtypes = [ctypes.c_void_p]
x.XConnectionNumber.argtypes = [ctypes.c_void_p]
x.XPending.argtypes = [ctypes.c_void_p]
x.XInternAtom.restype = ctypes.c_ulong
x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
x.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + [ctypes.c_void_p] * 7


class XClassHint(ctypes.Structure):
    _fields_ = [("res_name", ctypes.c_char_p), ("res_class", ctypes.c_char_p)]


x.XGetClassHint.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XClassHint)]


class XWindowAttributes(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int),
                ("height", ctypes.c_int), ("border_width", ctypes.c_int), ("depth", ctypes.c_int),
                ("visual", ctypes.c_void_p), ("root", ctypes.c_ulong), ("c_class", ctypes.c_int),
                ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
                ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int),
                ("colormap", ctypes.c_ulong), ("map_installed", ctypes.c_int),
                ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long),
                ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p)]


x.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XWindowAttributes)]

# windows that vanish between the event and our look at them raise X errors:
# ignore them instead of exiting
ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda d, e: 0)

SubstructureNotifyMask = 1 << 19
UnmapNotify, MapNotify, ConfigureNotify, ClientMessage = 18, 19, 22, 33
MOVERESIZE_MOVE, MOVERESIZE_CANCEL = 8, 11


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%F %T ") + msg + "\n")
    except OSError:
        pass


def screens():
    """[(x, y, w, h, bottom_reserved_px, scale)] in X11 pixels, one per screen."""
    try:
        mons = {m["name"]: m for m in json.loads(subprocess.run(
            ["hyprctl", "monitors", "-j"], capture_output=True, text=True, timeout=2).stdout)}
        out = []
        lines = subprocess.run(["xrandr", "--listmonitors"], capture_output=True, text=True,
                               timeout=2).stdout.splitlines()[1:]
        for line in lines:          # " 0: +eDP-1 2880/300x1800/190+0+0  eDP-1"
            parts = line.split()
            geo, name = parts[2], parts[-1]
            w = int(geo.split("/")[0])
            h = int(geo.split("x")[1].split("/")[0])
            ox, oy = (int(v) for v in geo.split("+")[1:3])
            m = mons.get(name, {})
            # X11 pixels per logical pixel: 1 when Hyprland scales X11 apps,
            # the screen's scale with xwayland.force_zero_scaling
            side = "width" if m.get("transform", 0) % 2 else "height"
            scale = h / (m[side] / m["scale"]) if m.get(side) else 1.0
            reserved = (m.get("reserved") or [0, 0, 0, 0])[3]
            out.append((ox, oy, w, h, int(reserved * scale), scale))
        return out
    except Exception as e:
        log(f"screens: {e}")
        return []


def info(d, win):
    name = ctypes.c_char_p()
    title = ""
    if x.XFetchName(d, win, ctypes.byref(name)) and name.value:
        title = name.value.decode(errors="replace")
    hint = XClassHint()
    cls = ""
    if x.XGetClassHint(d, win, ctypes.byref(hint)):
        cls = (hint.res_class or b"").decode(errors="replace")
    attr = XWindowAttributes()
    if not x.XGetWindowAttributes(d, win, ctypes.byref(attr)):
        return None
    return title, cls, attr


class Toasts:
    """Steam animates a toast by moving its window step by step (in from the
    bottom, out again). Clamping every step fought that animation (the toast
    jumped back and forth – it flickered). Instead every position Steam sets
    is shifted up by the taskbar's height plus the gap: the animation runs
    as Steam made it, just above the taskbar. Our own moves are recognised
    and left alone; once Steam stops moving it, the toast is lined up exactly
    (in case Steam keeps a margin of its own)."""

    def __init__(self, d):
        self.d = d
        self.ours = {}              # window -> (x, y) we put it at
        self.seen = set()
        self.settle = {}            # window -> time of Steam's last move
        self.hidden = set()         # windows faded out while Steam moves them
        self.shown = set()          # resting in place, visible

    @staticmethod
    def alpha(v):
        """Hide / show the toast (Hyprland draws it – hyprland.lua SteamToastAlpha)."""
        try:
            subprocess.Popen(["hyprctl", "eval", f"SteamToastAlpha({v})"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def place(self, win, nx, ny):
        self.ours[win] = (nx, ny)
        x.XMoveWindow(self.d, win, nx, ny)
        x.XRaiseWindow(self.d, win)
        x.XFlush(self.d)

    def event(self, win, kind):
        got = info(self.d, win)
        if not got:
            return
        title, cls, a = got
        if not a.override_redirect or cls.lower() != "steam" or a.height > MAX_H:
            return
        if win not in self.seen:
            self.seen.add(win)
            log(f"toast 0x{win:x} {title!r} class={cls} at {a.x},{a.y} size {a.width}x{a.height}")
        if self.ours.get(win) == (a.x, a.y):
            return                  # our own move coming back
        # Steam moves it (sliding in, or out again after resting): invisible
        # meanwhile – a map alone (menus) doesn't count
        if kind == ConfigureNotify and win not in self.hidden:
            self.hidden.add(win)
            self.shown.discard(win)
            self.alpha(0)
        scr = screen_of(a.x + a.width // 2, a.y)
        if not scr:
            return
        sx, sy, sw, sh, res, scale = scr
        if res <= 0:
            return                  # no taskbar here
        lift = res + int(GAP_BOTTOM * scale)
        right = sx + sw - int(GAP_RIGHT * scale)
        nx = min(a.x, right - a.width)
        ny = a.y - lift if a.y + a.height > sy + sh - res - 2 * lift else a.y
        self.place(win, nx, ny)
        self.settle[win] = time.monotonic()

    def tick(self):
        """Steam done moving a toast (0.3 s quiet): exactly in place."""
        now = time.monotonic()
        for win, t in list(self.settle.items()):
            if now - t < 0.3:
                continue
            del self.settle[win]
            got = info(self.d, win)
            if not got or got[2].map_state != 2:      # gone / not shown
                self.hidden.discard(win)
                continue
            a = got[2]
            scr = screen_of(a.x + a.width // 2, a.y)
            if not scr or scr[4] <= 0:
                continue
            sx, sy, sw, sh, res, scale = scr
            bottom = sy + sh - res - int(GAP_BOTTOM * scale)
            right = sx + sw - int(GAP_RIGHT * scale)
            want = (min(a.x, right - a.width), bottom - a.height)
            # only a toast resting near the bottom (not one on its way out)
            if abs(want[1] - a.y) <= 3 * int(GAP_BOTTOM * scale) + res:
                if want != (a.x, a.y):
                    self.place(win, *want)
                    log(f"  settled 0x{win:x} at {want[0]},{want[1]}")
                if win in self.hidden:          # resting in place: fade in
                    self.hidden.discard(win)
                    self.shown.add(win)
                    self.alpha(1)


class Drag:
    """Steam asked to be moved: the window follows the pointer (hyprland.lua
    SteamMove) for as long as the mouse button that started it is held."""

    def __init__(self, d, root):
        self.d, self.root = d, root
        self.atom = x.XInternAtom(d, b"_NET_WM_MOVERESIZE", False)
        self.mask = 0               # the held button's mask while moving

    @staticmethod
    def lua(arg):
        try:
            subprocess.Popen(["hyprctl", "eval", f'SteamMove("{arg}")'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def buttons(self):
        r, c = ctypes.c_ulong(), ctypes.c_ulong()
        rx, ry, wx, wy, m = (ctypes.c_int() for _ in range(5))
        if not x.XQueryPointer(self.d, self.root, ctypes.byref(r), ctypes.byref(c),
                               ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx),
                               ctypes.byref(wy), ctypes.byref(m)):
            return 0
        return m.value

    def message(self, ev):
        # XClientMessageEvent as longs: type, serial, send_event, display,
        # window, message_type, format, data.l[0..4]
        if ev[5] != self.atom:
            return
        win, direction, button = ev[4], ev[9], ev[10]
        got = info(self.d, win)
        if not got or got[1].lower() != "steam":
            return
        if direction == MOVERESIZE_MOVE:
            # the button it was started with (1–5); 0 = any of them
            self.mask = (1 << (7 + button)) if 1 <= button <= 5 else (0x1f << 8)
            log(f"move 0x{win:x} {got[0]!r} (button {button})")
            self.lua("start")
        elif direction == MOVERESIZE_CANCEL and self.mask:
            self.end()

    def end(self):
        self.mask = 0
        self.lua("end")

    def tick(self):
        if self.mask and not self.buttons() & self.mask:
            self.end()


_screens = {"t": 0, "list": []}


def screen_of(px, py):
    if time.monotonic() - _screens["t"] > 5:          # screens change rarely
        _screens["list"], _screens["t"] = screens(), time.monotonic()
    # by the horizontal place first: Steam starts its slide-in below the
    # screen's bottom edge, where no screen is
    hits = [scr for scr in _screens["list"] if scr[0] <= px < scr[0] + scr[2]]
    for scr in hits:
        if scr[1] <= py < scr[1] + scr[3]:
            return scr
    return hits[0] if hits else None


def main():
    x.XSetErrorHandler(ERROR_HANDLER)
    d = None
    for _ in range(60):             # XWayland starts with the first X11 app
        d = x.XOpenDisplay(None)
        if d:
            break
        time.sleep(5)
    if not d:
        sys.exit("steam-toasts: no X display")
    root = x.XDefaultRootWindow(d)
    x.XSelectInput(d, root, SubstructureNotifyMask)
    x.XFlush(d)
    ev = (ctypes.c_long * 24)()     # XEvent: 192 bytes
    toasts = Toasts(d)
    drag = Drag(d, root)
    fd = x.XConnectionNumber(d)
    while True:
        # wait for X events, but wake up now and then to line toasts up –
        # often while a move runs (to see the mouse button go up)
        if not x.XPending(d):
            select.select([fd], [], [], 0.015 if drag.mask else 0.1)
            toasts.tick()
            drag.tick()
            continue
        x.XNextEvent(d, ev)
        kind = ev[0] & 0xffffffff
        if kind in (MapNotify, ConfigureNotify):
            # MapNotify / ConfigureNotify: type, serial, send_event, display,
            # event, window – the window is the 6th long
            toasts.event(ev[5], kind)
        elif kind == ClientMessage:
            drag.message(ev)
        elif kind == UnmapNotify:
            toasts.ours.pop(ev[5], None)
            toasts.settle.pop(ev[5], None)
            toasts.shown.discard(ev[5])
            if ev[5] in toasts.hidden:              # gone: nothing stays hidden
                toasts.hidden.discard(ev[5])
                toasts.alpha(1)


if __name__ == "__main__":
    main()
