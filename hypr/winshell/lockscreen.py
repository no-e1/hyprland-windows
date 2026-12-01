#!/usr/bin/env python3
"""Lock screen like Windows 11 (started by scripts/lock.sh).

  1. the lock screen: the desktop background with the time and date
  2. any key or a click: the time slides away, the background blurs and the
     sign-in appears – profile picture, name, password field
Password (PAM) and fingerprint (fprintd) both unlock; the fingerprint works
in both steps, like Windows Hello. Wi-Fi and battery are shown bottom right.

It uses the Wayland session lock (ext-session-lock), so the compositor keeps
the desktop hidden until it unlocks. If this program ever fails, lock.sh
starts hyprlock instead – the screen never ends up unlocked or stuck.

  lockscreen.py              lock the screen
  lockscreen.py --standby    load everything and wait; SIGUSR1 locks at once
                             (lock.sh keeps one ready, so Win + L is instant)
  lockscreen.py --preview    show it in a normal window, nothing is locked
                             (add "signin" to start at the sign-in step,
                             "fpdemo" to play the fingerprint animations:
                             touch, not recognized, touch, recognized)
"""
import ctypes
import ctypes.util
import os
import pwd
import signal
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

try:                                    # the fingerprint show (fingerfx.py); without it
    from fingerfx import FingerprintFX, LockFX  # a plain fingerprint symbol, the lock still works
except Exception as e:                  # noqa: BLE001
    print("lockscreen: no fingerprint animation:", e, file=sys.stderr)
    FingerprintFX = LockFX = None

PREVIEW = "--preview" in sys.argv
STANDBY = "--standby" in sys.argv
RUN = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
STANDBY_PID = os.path.join(RUN, "lockscreen-standby.pid")   # waiting, ready to lock
RESULT = os.path.join(RUN, "lockscreen.result")             # "unlocked" after a real unlock
STANDBY_LOCK = None                                         # held while waiting (main)
ACTIVE = os.path.join(RUN, "lockscreen.active")             # exists while it locks: winshell's
                                                            # fingerprint pop-up stays out of it
if PREVIEW:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell as LS  # noqa: E402
else:
    gi.require_version("Gtk4SessionLock", "1.0")
    from gi.repository import Gtk4SessionLock as SL  # noqa: E402

USER = pwd.getpwuid(os.getuid()).pw_name
CACHE = os.path.expanduser("~/.cache/hyprlock")
PAM_SERVICE = "password-auth"       # Fedora's stack without the fingerprint step
SIGNIN_IDLE = 45                    # s without input: back to the lock screen
LEAVE_MS = 270                      # unlock fade-out (.lock-root.leaving)


def display_name():
    gecos = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    name = gecos or USER
    return name[:1].upper() + name[1:]


# ── password check (PAM, through ctypes) ──────────────────────────────────
class PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_void_p), ("resp_retcode", ctypes.c_int)]


CONV_FUNC = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int,
                             ctypes.POINTER(ctypes.POINTER(PamMessage)),
                             ctypes.POINTER(ctypes.POINTER(PamResponse)), ctypes.c_void_p)


class PamConv(ctypes.Structure):
    _fields_ = [("conv", CONV_FUNC), ("appdata_ptr", ctypes.c_void_p)]


_pam = ctypes.CDLL(ctypes.util.find_library("pam"))
_libc = ctypes.CDLL(ctypes.util.find_library("c"))
_libc.calloc.restype = ctypes.c_void_p
_libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
_libc.strdup.restype = ctypes.c_void_p
_libc.strdup.argtypes = [ctypes.c_char_p]
_pam.pam_start.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PamConv),
                           ctypes.POINTER(ctypes.c_void_p)]
_pam.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
_pam.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
_pam.pam_acct_mgmt.argtypes = [ctypes.c_void_p, ctypes.c_int]


def pam_check(password):
    secret = password.encode()

    @CONV_FUNC
    def conv(n, msgs, resp, _data):
        arr = _libc.calloc(n, ctypes.sizeof(PamResponse))   # PAM frees it
        if not arr:
            return 5                                        # PAM_BUF_ERR
        r = ctypes.cast(arr, ctypes.POINTER(PamResponse))
        for i in range(n):
            if msgs[i].contents.msg_style in (1, 2):        # PROMPT_ECHO_OFF / ON
                r[i].resp = _libc.strdup(secret)
        resp[0] = r
        return 0

    handle = ctypes.c_void_p()
    c = PamConv(conv, None)
    if _pam.pam_start(PAM_SERVICE.encode(), USER.encode(), ctypes.byref(c), ctypes.byref(handle)) != 0:
        return False
    rc = _pam.pam_authenticate(handle, 0)
    if rc == 0:
        # the password is right – is the account still allowed in (not
        # locked or expired)? Like every other login screen does.
        rc = _pam.pam_acct_mgmt(handle, 0)
    _pam.pam_end(handle, rc)
    return rc == 0


# ── fingerprint (fprintd over D-Bus) ──────────────────────────────────────
class Fingerprint:
    MESSAGES = {
        "verify-no-match": "Couldn't recognize your fingerprint. Try again.",
        "verify-retry-scan": "Try again",
        "verify-swipe-too-short": "Try again",
        "verify-finger-not-centered": "Center your finger and try again",
        "verify-remove-and-retry": "Lift your finger and try again",
    }

    def __init__(self, on_match, on_message, on_ready=None, on_fail=None, on_touch=None):
        self.on_match, self.on_message = on_match, on_message
        self.on_ready, self.on_fail, self.on_touch = on_ready, on_fail, on_touch
        self.dev = None
        self.closed = False
        threading.Thread(target=self.open, daemon=True).start()

    def open(self):
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            mgr = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, "net.reactivated.Fprint",
                                         "/net/reactivated/Fprint/Manager", "net.reactivated.Fprint.Manager", None)
            path = mgr.call_sync("GetDefaultDevice", None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
            dev = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, "net.reactivated.Fprint",
                                         path, "net.reactivated.Fprint.Device", None)
            fingers = dev.call_sync("ListEnrolledFingers", GLib.Variant("(s)", (USER,)),
                                    Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
            if not fingers:
                return
            dev.call_sync("Claim", GLib.Variant("(s)", (USER,)), Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error as e:
            print("lockscreen: no fingerprint:", e.message, file=sys.stderr)
            return
        GLib.idle_add(self.ready, dev)

    def ready(self, dev):
        if self.closed:
            self.release(dev)
            return False
        self.dev = dev
        dev.connect("g-signal", self.on_signal)
        dev.connect("g-properties-changed", self.on_props)
        self.verify()
        if self.on_ready:
            self.on_ready()
        return False

    def verify(self):
        if self.dev and not self.closed:
            self.dev.call("VerifyStart", GLib.Variant("(s)", ("any",)), Gio.DBusCallFlags.NONE, -1, None,
                          lambda d, res: self.finish(d, res))
        return False

    @staticmethod
    def finish(dev, res):
        try:
            dev.call_finish(res)
        except GLib.Error as e:
            print("lockscreen: fingerprint:", e.message, file=sys.stderr)

    def on_props(self, _proxy, changed, _invalidated):
        """finger-present (fprintd 1.92+): a finger lies on the reader."""
        present = changed.unpack().get("finger-present")
        if present is not None and self.on_touch and not self.closed:
            self.on_touch(bool(present))

    def on_signal(self, _proxy, _sender, name, params):
        if name != "VerifyStatus" or self.closed:
            return
        result, done = params.unpack()
        if result == "verify-match":
            self.on_match()
            return
        if result == "verify-no-match" and self.on_fail:
            self.on_fail()
        if result in self.MESSAGES:
            self.on_message(self.MESSAGES[result])
        if done:                                    # start over for the next try
            self.dev.call("VerifyStop", None, Gio.DBusCallFlags.NONE, -1, None,
                          lambda d, res: (self.finish(d, res), GLib.timeout_add(300, self.verify)))

    def close(self):
        self.closed = True
        if self.dev:
            self.release(self.dev)
            self.dev = None

    @staticmethod
    def release(dev):
        for method in ("VerifyStop", "Release"):
            try:
                dev.call_sync(method, None, Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass


# ── status icons (Wi-Fi, battery) ─────────────────────────────────────────
def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=4).stdout
    except Exception:
        return ""


def status_icons():
    net = "win11-wifi-off"
    for line in sh(["nmcli", "-t", "-f", "TYPE,STATE", "dev"]).splitlines():
        if line.startswith("ethernet:connected"):
            net = "win11-ethernet"
    if net == "win11-wifi-off":
        for line in sh(["nmcli", "-t", "-f", "ACTIVE,SIGNAL", "dev", "wifi", "list", "--rescan", "no"]).splitlines():
            if line.startswith("yes:"):
                sig = int(line.split(":")[1] or 0)
                net = f"win11-wifi-{min(4, 1 + sig // 25)}"
    bat = None
    try:
        cap = int(open("/sys/class/power_supply/BAT0/capacity").read())
        st = open("/sys/class/power_supply/BAT0/status").read().strip()
        kind = {"Charging": "-charging", "Full": "-plugged", "Not charging": "-plugged"}.get(st, "")
        bat = f"win11-battery-{round(cap, -1)}{kind}"
    except (OSError, ValueError):
        pass
    return net, bat


# ── the screen ────────────────────────────────────────────────────────────
CSS = """
/* Windows-like: the lock screen fades in over the desktop on Win + L and out
   again on unlock (Hyprland misc.session_lock_xray shows the desktop behind
   the see-through parts – only while it fades; then it's fully opaque) */
window.lock { background: transparent; }
.lock-root { background: #18181c; opacity: 0; transition: opacity 240ms ease-out; }
.lock-root.shown { opacity: 1; }
.lock-root.leaving { opacity: 0; transform: scale(1.35); transition: opacity 260ms ease-in, transform 260ms ease-in; }
/* the show (fingerfx.py): the screen shakes when the finger is wrong, and
   punches in at the boom when it's right */
@keyframes fx-shake {
    0%   { transform: translate(0, 0); }
    10%  { transform: translate(-22px, 6px) rotate(-0.6deg); }
    20%  { transform: translate(18px, -8px) rotate(0.5deg); }
    30%  { transform: translate(-16px, 4px); }
    45%  { transform: translate(12px, -3px) rotate(0.3deg); }
    60%  { transform: translate(-8px, 2px); }
    75%  { transform: translate(5px, 0); }
    100% { transform: translate(0, 0); }
}
.lock-root.fx-shake { animation: fx-shake 600ms ease-out; }
@keyframes fx-boom {
    0%   { transform: scale(1); }
    18%  { transform: scale(1.06); }
    40%  { transform: scale(0.985); }
    100% { transform: scale(1.02); }
}
.lock-root.fx-boom { animation: fx-boom 700ms ease-out forwards; }
/* neon clock and name that glitch now and then */
@keyframes fx-neon {
    0%, 100% { text-shadow: 0 0 12px rgba(76, 194, 255, 0.9), 0 0 38px rgba(76, 194, 255, 0.55), 0 0 80px rgba(255, 56, 210, 0.35); }
    50%      { text-shadow: 0 0 18px rgba(76, 194, 255, 1), 0 0 60px rgba(76, 194, 255, 0.7), 0 0 120px rgba(255, 56, 210, 0.5); }
}
@keyframes fx-glitch {
    0%, 91%, 100% { transform: none; }
    92% { transform: translate(-6px, 0) skewX(-12deg); text-shadow: 6px 0 rgba(255, 30, 80, 0.9), -6px 0 rgba(30, 230, 255, 0.9); }
    93% { transform: translate(8px, -2px) skewX(8deg); text-shadow: -8px 0 rgba(255, 30, 80, 0.9), 8px 0 rgba(30, 230, 255, 0.9); }
    94% { transform: translate(-3px, 2px); text-shadow: 3px 0 rgba(255, 30, 80, 0.9), -3px 0 rgba(30, 230, 255, 0.9); }
    95% { transform: none; }
    97% { transform: translate(4px, 0) skewX(-4deg); text-shadow: -4px 0 rgba(255, 30, 80, 0.8), 4px 0 rgba(30, 230, 255, 0.8); }
}
/* Until the first key or finger it is a plain Windows lock screen: all of
   the show only applies with .revealed (LockScreen.reveal) */
.lock-root.revealed .clock, .lock-root.revealed .date, .lock-root.revealed .name { animation: fx-neon 2600ms ease-in-out infinite; }
.lock-root.revealed .stage1 .clock { animation: fx-neon 2600ms ease-in-out infinite, fx-glitch 5300ms linear infinite; }
.lock-root.revealed .stage2 .name { animation: fx-neon 2600ms ease-in-out infinite, fx-glitch 7100ms linear infinite; }
/* fingerprint (Windows Hello): a quiet pulsing symbol – revealed, fingerfx.py draws it */
.fp-box { margin-top: 14px; margin-bottom: 4px; }
.fp-low { margin-bottom: 56px; transition: opacity 220ms ease-out; }
.lock-root.revealed .fp-box { margin-top: 56px; margin-bottom: 34px; }
.lock-root.revealed .fp-low { margin-bottom: 90px; }
@keyframes fp-pulse {
    0%   { opacity: 0.55; }
    50%  { opacity: 1; }
    100% { opacity: 0.55; }
}
.fp-plain { animation: fp-pulse 2000ms ease-in-out infinite; }
.signin .fp-low { opacity: 0; }
/* the fake FBI identification (fingerfx.py) takes the whole stage */
.lock-root.verifying .stage1, .lock-root.verifying .stage2, .lock-root.verifying .fp-low { opacity: 0; transition: opacity 200ms ease-out; }
.tint { background: rgba(0, 0, 0, 0.12); transition: background-color 300ms ease-out; }
.signin .tint { background: rgba(0, 0, 0, 0.28); }
.bg-blur { opacity: 0; transition: opacity 320ms ease-out; }
.signin .bg-blur { opacity: 1; }

.stage1 { transition: opacity 260ms ease-out, transform 320ms cubic-bezier(0.2, 0.8, 0.2, 1); }
.signin .stage1 { opacity: 0; transform: translateY(-90px); }
.clock { color: white; font-family: "Inter Display", Inter; font-weight: 500; font-size: 124px; }
.date { color: white; font-family: Inter; font-weight: 500; font-size: 23px; margin-top: -6px; }

.stage2 { opacity: 0; transform: scale(0.96); transition: opacity 260ms ease-out 60ms, transform 300ms cubic-bezier(0.2, 0.8, 0.2, 1) 60ms; }
.signin .stage2 { opacity: 1; transform: none; }
.avatar { border-radius: 9999px; background: rgba(255, 255, 255, 0.12); }
.name { color: white; font-family: Inter; font-weight: 600; font-size: 27px; margin-top: 18px; }
entry.password, passwordentry.password {
    min-width: 290px; min-height: 34px; margin-top: 22px;
    color: white; caret-color: white;
    background: rgba(0, 0, 0, 0.32);
    border: 1px solid rgba(255, 255, 255, 0.38); border-radius: 4px;
    box-shadow: none; outline: none;
}
passwordentry.password:focus-within { border-color: rgba(255, 255, 255, 0.7); }
.lock-root.revealed passwordentry.password {
    min-width: 320px; min-height: 38px;
    caret-color: #ff38d2;
    font-family: "JetBrains Mono", monospace; letter-spacing: 3px;
    background: rgba(4, 6, 20, 0.72);
    border: 1px solid rgba(76, 194, 255, 0.75); border-radius: 4px;
    box-shadow: 0 0 14px rgba(76, 194, 255, 0.45), inset 0 0 12px rgba(76, 194, 255, 0.18);
    outline: none;
}
.lock-root.revealed passwordentry.password:focus-within {
    border-color: rgba(140, 220, 255, 1);
    box-shadow: 0 0 22px rgba(76, 194, 255, 0.7), 0 0 60px rgba(255, 56, 210, 0.3), inset 0 0 14px rgba(76, 194, 255, 0.25);
}
/* every key: the field flashes, the screen kicks (two classes take turns
   so the animation starts again on every key) */
@keyframes fx-hit-a {
    0%   { box-shadow: 0 0 40px rgba(255, 56, 210, 1), 0 0 110px rgba(76, 194, 255, 0.8), inset 0 0 30px rgba(255, 255, 255, 0.5);
           border-color: white; }
    100% { box-shadow: 0 0 22px rgba(76, 194, 255, 0.7), 0 0 60px rgba(255, 56, 210, 0.3), inset 0 0 14px rgba(76, 194, 255, 0.25); }
}
@keyframes fx-hit-b {
    0%   { box-shadow: 0 0 40px rgba(255, 56, 210, 1), 0 0 110px rgba(76, 194, 255, 0.8), inset 0 0 30px rgba(255, 255, 255, 0.5);
           border-color: white; }
    100% { box-shadow: 0 0 22px rgba(76, 194, 255, 0.7), 0 0 60px rgba(255, 56, 210, 0.3), inset 0 0 14px rgba(76, 194, 255, 0.25); }
}
.lock-root.revealed passwordentry.password.hit-a { animation: fx-hit-a 260ms ease-out; }
.lock-root.revealed passwordentry.password.hit-b { animation: fx-hit-b 260ms ease-out; }
@keyframes fx-kick-a {
    0%   { transform: translate(0, 0); }
    25%  { transform: translate(-5px, 3px); }
    50%  { transform: translate(4px, -2px); }
    100% { transform: translate(0, 0); }
}
@keyframes fx-kick-b {
    0%   { transform: translate(0, 0); }
    25%  { transform: translate(-5px, 3px); }
    50%  { transform: translate(4px, -2px); }
    100% { transform: translate(0, 0); }
}
.lock-root.kick-a { animation: fx-kick-a 140ms ease-out; }
.lock-root.kick-b { animation: fx-kick-b 140ms ease-out; }
.lock-root.kick-del { animation: fx-shake 220ms ease-out; }
passwordentry.password text placeholder { color: rgba(255, 255, 255, 0.72); }
passwordentry.password image { color: white; }
.message { color: rgba(255, 255, 255, 0.92); font-family: Inter; font-size: 13px; margin-top: 16px; }
.lock-root.revealed .avatar { box-shadow: 0 0 30px rgba(76, 194, 255, 0.6), 0 0 80px rgba(255, 56, 210, 0.35); }
.lock-root.revealed .message { font-family: "JetBrains Mono", monospace; letter-spacing: 1px; text-shadow: 0 0 10px rgba(76, 194, 255, 0.9); }
.message.error { color: white; font-weight: 600; }

.status { margin: 0 26px 22px 0; }
.status image { color: white; margin-left: 14px; -gtk-icon-shadow: 0 1px 3px rgba(0, 0, 0, 0.5); }
"""


class LockScreen:
    AVATAR = 150                # px, the round profile picture
    def __init__(self, app, start_signin=False):
        self.app = app
        self.screens = []
        self.signin = False
        self.busy = False
        self.idle_id = 0
        self.wall = os.path.join(CACHE, "wallpaper")
        self.face = os.path.join(CACHE, "face")
        self.blur_tex = None
        threading.Thread(target=self.make_blur, daemon=True).start()
        self.fp = None if PREVIEW else Fingerprint(self.fp_match, self.say, self.fp_ready, self.fp_fail,
                                                   self.fp_touch)
        self.start_signin = start_signin

    # blurred copy of the background for the sign-in step (Pillow, small)
    def make_blur(self):
        try:
            from PIL import Image, ImageFilter
            src = os.path.realpath(self.wall)
            out = os.path.join(CACHE, "wallpaper-blur.jpg")
            if not (os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(src)
                    and open(out + ".src").read() == src):
                im = Image.open(src).convert("RGB")
                im.thumbnail((640, 640))
                im = im.filter(ImageFilter.GaussianBlur(14))
                im.save(out, quality=88)
                with open(out + ".src", "w") as f:
                    f.write(src)
            tex = Gdk.Texture.new_from_filename(out)
            GLib.idle_add(self.set_blur, tex)
        except Exception as e:
            print("lockscreen: no blurred background:", e, file=sys.stderr)

    def set_blur(self, tex):
        self.blur_tex = tex
        for s in self.screens:
            s["blur"].set_paintable(tex)
        return False

    def build(self, primary, height=900):
        root = Gtk.Overlay()
        root.add_css_class("lock-root")
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, hexpand=True, vexpand=True)
        if os.path.exists(self.wall):
            pic.set_filename(self.wall)
        root.set_child(pic)
        blur = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        blur.add_css_class("bg-blur")
        if self.blur_tex:
            blur.set_paintable(self.blur_tex)
        root.add_overlay(blur)
        tint = Gtk.Box(hexpand=True, vexpand=True)
        tint.add_css_class("tint")
        root.add_overlay(tint)
        # the whole screen joins the show (fingerfx.LockFX): grid, plexus,
        # waves, scanlines, HUD – it follows the fingerprint in front
        fx_ref = {}
        if LockFX:
            layer = LockFX(lambda: (fx_ref["img"] if self.signin else fx_ref["low"]) if fx_ref else None,
                           display_name().split()[0] if display_name() else USER)
            root.add_overlay(layer)
            fx_ref["layer"] = layer

        # 1. time and date
        s1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        s1.add_css_class("stage1")
        s1.set_can_target(False)
        clock = Gtk.Label()
        clock.add_css_class("clock")
        date = Gtk.Label()
        date.add_css_class("date")
        s1.append(clock)
        s1.append(date)
        root.add_overlay(s1)

        # 2. sign-in
        s2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        s2.add_css_class("stage2")
        av_box = Gtk.Box(halign=Gtk.Align.CENTER)
        av_box.add_css_class("avatar")
        av_box.set_overflow(Gtk.Overflow.HIDDEN)
        av = Gtk.Image(pixel_size=self.AVATAR)          # fixed size, sharp on HiDPI
        if os.path.exists(self.face):
            try:
                av.set_from_paintable(Gdk.Texture.new_from_filename(self.face))
            except GLib.Error:
                pass
        av_box.append(av)
        s2.append(av_box)
        name = Gtk.Label(label=display_name())
        name.add_css_class("name")
        s2.append(name)
        # fingerprint (Windows Hello): shown once the reader is ready
        fp_img = self.fp_widget(120)
        fp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        fp_box.add_css_class("fp-box")
        fp_plain = Gtk.Image(icon_name="win11-fingerprint", pixel_size=36)   # until revealed
        fp_plain.add_css_class("fp-plain")
        fp_box.append(fp_plain)
        fp_box.append(fp_img)
        fp_img.set_visible(not FingerprintFX)
        fp_box.set_visible(False)
        s2.append(fp_box)
        entry = None
        if primary:
            entry = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Password", halign=Gtk.Align.CENTER)
            entry.add_css_class("password")
            entry.connect("activate", lambda e: self.try_password(e.get_text()))
            entry.connect("changed", self.on_changed)
            entry.last_len = 0
            s2.append(entry)
        msg = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
        msg.add_css_class("message")
        s2.append(msg)
        s2.set_can_target(False)
        root.add_overlay(s2)

        # the same fingerprint symbol at the bottom of the first screen (the
        # one with the clock); it goes with the clock when the sign-in comes
        fp_low = self.fp_widget(100)
        fp_low_box = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.END)
        fp_low_box.add_css_class("fp-low")
        fp_low_plain = Gtk.Image(icon_name="win11-fingerprint", pixel_size=32)
        fp_low_plain.add_css_class("fp-plain")
        fp_low_box.append(fp_low_plain)
        fp_low_box.append(fp_low)
        fp_low.set_visible(not FingerprintFX)
        fp_low_box.set_can_target(False)
        fp_low_box.set_visible(False)
        root.add_overlay(fp_low_box)
        if "layer" in fx_ref and FingerprintFX:
            fx_ref["img"], fx_ref["low"] = fp_img, fp_low
            fx_ref["layer"].bind(entry=entry, avatar=av_box, active=lambda: self.signin)

        # Wi-Fi and battery, bottom right (just shown, not clickable)
        st = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.END)
        st.add_css_class("status")
        st.set_can_target(False)
        net = Gtk.Image(pixel_size=20)
        bat = Gtk.Image(pixel_size=24)
        st.append(net)
        st.append(bat)
        root.add_overlay(st)

        s1.set_margin_top(int(height * 0.11))

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        click = Gtk.GestureClick()
        click.connect("pressed", lambda *_: self.show_signin())
        root.add_controller(click)
        screen = {"root": root, "clock": clock, "date": date, "entry": entry, "msg": msg,
                  "fp_box": fp_box, "fp_img": fp_img, "fp_low_box": fp_low_box,
                  "fp_imgs": (fp_img, fp_low) + ((fx_ref["layer"],) if "layer" in fx_ref else ()),
                  "fp_plain": (fp_plain, fp_low_plain), "fp_fx": (fp_img, fp_low),
                  "blur": blur, "s1": s1, "s2": s2, "net": net, "bat": bat, "keys": keys}
        self.screens.append(screen)
        return root, keys

    # ── fingerprint animations (fingerfx.py) ──
    @staticmethod
    def fp_widget(size):
        if FingerprintFX:
            return FingerprintFX(size)
        return Gtk.Image(icon_name="win11-fingerprint", pixel_size=size // 2)

    def fp_each(self, fx, icon=None):
        for s in self.screens:
            for w in s["fp_imgs"]:
                if isinstance(w, Gtk.Image):
                    if icon:
                        w.set_from_icon_name(icon)
                else:
                    fx(w)

    def fp_ready(self):
        for s in self.screens:
            s["fp_box"].set_visible(True)
            s["fp_low_box"].set_visible(True)

    def fp_touch(self, on):
        if on:
            self.reveal()
        self.fp_each(lambda w: w.set_touch(on))

    def fp_fail(self):
        """Not recognized: red glitch, shake, a red shockwave – then waiting again."""
        self.reveal()
        self.fp_each(lambda w: (w.set_touch(False), w.set_state("fail")), "win11-fingerprint-fail")
        for s in self.screens:
            s["root"].remove_css_class("fx-shake")
            GLib.timeout_add(16, lambda r=s["root"]: r.add_css_class("fx-shake") and False)
            GLib.timeout_add(700, lambda r=s["root"]: r.remove_css_class("fx-shake") and False)
        if not FingerprintFX:
            GLib.timeout_add(900, lambda: self.fp_each(None, "win11-fingerprint") and False)
        elif self.layers() and not getattr(self, "matching", False):
            # the red scan and the ✂ take the stage for a moment
            for s in self.screens:
                s["root"].add_css_class("verifying")
            self.deny_id = getattr(self, "deny_id", 0) + 1
            GLib.timeout_add(int(LockFX.DENY_S * 1000), lambda n=self.deny_id: self.deny_done(n) and False)

    def deny_done(self, n):
        if n == self.deny_id and not getattr(self, "matching", False):
            for s in self.screens:
                s["root"].remove_css_class("verifying")
            entry = next((s["entry"] for s in self.screens if s["entry"]), None)
            if entry and self.signin:
                entry.grab_focus()

    def fp_match(self):
        """Recognized: first the fake FBI identification (fingerprint,
        retina, face, DNA, anatomy, databases – fingerfx.LockFX "verify"),
        the casino bonus round with SIX SEVEN, then the boom, then unlock."""
        if getattr(self, "matching", False):
            return
        self.matching = True
        self.reveal()
        layers = self.layers()
        if not layers:
            self.fp_boom()
            return
        self.fp_each(lambda w: w.set_state("verify") if isinstance(w, LockFX) else w.set_touch(True))
        for s in self.screens:                  # the panel takes the stage
            s["root"].add_css_class("verifying")
        GLib.timeout_add(int(LockFX.VERIFY_S * 1000), lambda: self.fp_casino() and False)

    def fp_casino(self):
        """The casino bonus round and SIX SEVEN, then the boom."""
        for layer in self.layers():
            layer.set_state("casino")
        GLib.timeout_add(int(LockFX.CASINO_S * 1000), lambda: self.fp_boom() and False)

    def fp_boom(self):
        """Green, flash, shockwaves, sparks, a check – then unlock."""
        for s in self.screens:
            s["root"].remove_css_class("verifying")
        self.fp_each(lambda w: (w.set_touch(False), w.set_state("match")), "win11-fingerprint-ok")
        for s in self.screens:
            GLib.timeout_add(int(FingerprintFX.BOOM * 1000) if FingerprintFX else 0,
                             lambda r=s["root"]: r.add_css_class("fx-boom") and False)
        wait = FingerprintFX.MATCH_UNLOCK_MS if FingerprintFX else 420
        GLib.timeout_add(wait, lambda: self.unlock() and False)

    def fade_in(self):
        for s in self.screens:
            s["root"].add_css_class("shown")
        return False

    def fade_out(self):
        for s in self.screens:
            s["root"].add_css_class("leaving")

    def tick(self):
        now = GLib.DateTime.new_now_local()
        for s in self.screens:
            s["clock"].set_text(now.format("%H:%M"))
            s["date"].set_text(now.format("%A, %B %-d"))
        GLib.timeout_add(1000 - now.get_microsecond() // 1000 + 5, self.tick)
        return False

    def update_status(self):
        def done(res):
            net, bat = res
            for s in self.screens:
                s["net"].set_from_icon_name(net)
                s["bat"].set_visible(bool(bat))
                if bat:
                    s["bat"].set_from_icon_name(bat)
        threading.Thread(target=lambda: GLib.idle_add(done, status_icons()), daemon=True).start()
        return True

    # ── steps ──
    def show_signin(self):
        if not self.signin:
            self.signin = True
            for s in self.screens:
                s["root"].add_css_class("signin")
                s["s2"].set_can_target(True)
        for s in self.screens:
            if s["entry"]:
                s["entry"].grab_focus()
        self.touch()

    def show_lock(self):
        self.signin = False
        for s in self.screens:
            s["root"].remove_css_class("signin")
            s["s2"].set_can_target(False)
            if s["entry"]:
                s["entry"].set_text("")
        if self.idle_id:
            GLib.source_remove(self.idle_id)
            self.idle_id = 0

    def touch(self):
        if self.idle_id:
            GLib.source_remove(self.idle_id)
        self.idle_id = GLib.timeout_add_seconds(SIGNIN_IDLE, self.idle_back)

    def idle_back(self):
        self.idle_id = 0
        if not self.busy:
            self.show_lock()
        return False

    def on_key(self, _c, keyval, _code, state):
        if keyval in (Gdk.KEY_Shift_L, Gdk.KEY_Shift_R, Gdk.KEY_Control_L, Gdk.KEY_Control_R,
                      Gdk.KEY_Alt_L, Gdk.KEY_Alt_R, Gdk.KEY_Super_L, Gdk.KEY_Super_R, Gdk.KEY_Caps_Lock):
            return False
        if not self.signin:
            if keyval == Gdk.KEY_Escape:
                return True
            self.show_signin()          # the first key only slides the lock screen away
            return True
        if keyval == Gdk.KEY_Escape:
            entry = next((s["entry"] for s in self.screens if s["entry"]), None)
            if entry and entry.get_text():
                entry.set_text("")
            else:
                self.show_lock()
            return True
        self.touch()
        return False

    # ── the reveal: a plain Windows lock screen until the first key / finger ──
    def reveal(self):
        if getattr(self, "revealed", False) or not FingerprintFX:
            return
        self.revealed = True
        for s in self.screens:
            s["root"].add_css_class("revealed")
            for w in s["fp_plain"]:
                w.set_visible(False)
            for w in s["fp_fx"]:
                w.set_visible(True)
            r = s["root"]
            r.remove_css_class("fx-shake")
            GLib.timeout_add(16, lambda r=r: r.add_css_class("fx-shake") and False)
            GLib.timeout_add(700, lambda r=r: r.remove_css_class("fx-shake") and False)
        for layer in self.layers():
            layer.reveal()

    # ── the password power mode (fingerfx.LockFX.key) ──
    def layers(self):
        return [w for s in self.screens for w in s["fp_imgs"] if LockFX and isinstance(w, LockFX)]

    def on_changed(self, e):
        self.touch()
        n = len(e.get_text())
        last, e.last_len = e.last_len, n
        if n > last:
            kind = "type"
            self.reveal()
        elif n < last and n > 0:
            kind = "delete"
        else:
            return
        for layer in self.layers():
            layer.key(kind, n)
        for s in self.screens:                          # the screen kicks
            r = s["root"]
            a, b = ("kick-a", "kick-b") if r.has_css_class("kick-b") or not r.has_css_class("kick-a") else ("kick-b", "kick-a")
            r.remove_css_class(b)
            r.add_css_class(a)
            if kind == "delete":
                r.add_css_class("kick-del")
                GLib.timeout_add(220, lambda r=r: r.remove_css_class("kick-del") and False)
        if e.has_css_class("hit-a"):
            e.remove_css_class("hit-a"); e.add_css_class("hit-b")
        else:
            e.remove_css_class("hit-b"); e.add_css_class("hit-a")

    def say(self, text, error=False):
        for s in self.screens:
            s["msg"].set_text(text)
            (s["msg"].add_css_class if error else s["msg"].remove_css_class)("error")

    def try_password(self, pw):
        if self.busy or not pw:
            return
        self.reveal()
        for layer in self.layers():
            layer.key("submit", len(pw))
        if PREVIEW:                                     # the demo: "meme" is right
            self.busy = True
            self.say("Checking…")
            GLib.timeout_add(900, lambda: self.checked(pw == "meme") and False)
            return
        self.busy = True
        entry = next((s["entry"] for s in self.screens if s["entry"]), None)
        if entry:
            entry.set_sensitive(False)
        self.say("Checking…")

        def check():
            ok = pam_check(pw)
            GLib.idle_add(self.checked, ok)
        threading.Thread(target=check, daemon=True).start()

    def checked(self, ok):
        self.busy = False
        entry = next((s["entry"] for s in self.screens if s["entry"]), None)
        if ok:
            self.say("Welcome")
            if FingerprintFX:                           # the full show, then unlock
                self.fp_match()
            else:
                self.unlock()
            return False
        if entry:
            entry.set_sensitive(True)
            entry.last_len = 0
            entry.set_text("")
            entry.grab_focus()
        self.say("The password is incorrect. Try again.", error=True)
        if FingerprintFX:
            self.fp_fail()
        return False

    def unlock(self):
        if self.fp:
            self.fp.close()
        self.app.finish()


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=None, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.unlocked = False
        self.lock = None

    def do_activate(self):
        st = Gtk.Settings.get_default()   # unhinted text: round tops not cut off (see winshell.crisp_text)
        try:
            st.set_property("gtk-font-rendering", Gtk.FontRendering.MANUAL)
            st.set_property("gtk-xft-hinting", 0)
            st.set_property("gtk-xft-hintstyle", "hintnone")
        except (TypeError, AttributeError):
            pass
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.hold()
        if STANDBY:
            # everything is loaded: wait for lock.sh's signal, then lock at once
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGUSR1, self.start_lock)
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, lambda: self.quit_with(3))
            with open(STANDBY_PID, "w") as f:
                f.write(str(os.getpid()))
            return
        self.start_lock()

    def start_lock(self):
        if STANDBY:
            try:
                os.unlink(STANDBY_PID)          # used up: lock.sh starts the next one
            except OSError:
                pass
            if STANDBY_LOCK:
                STANDBY_LOCK.close()            # … and that one may wait now
        if not PREVIEW:
            open(ACTIVE, "w").close()
            OWN_ACTIVE[0] = True
            locked_hint(True)
        self.screen = LockScreen(self, start_signin=PREVIEW and "signin" in sys.argv)
        display = Gdk.Display.get_default()
        monitors = [display.get_monitors().get_item(i) for i in range(display.get_monitors().get_n_items())]
        if PREVIEW:
            self.preview_window(monitors[0])
        else:
            self.lock = SL.Instance.new()
            if not self.lock.lock():
                print("lockscreen: could not lock", file=sys.stderr)
                self.quit_with(2)
                return False
            for i, mon in enumerate(monitors):
                win = Gtk.Window(application=self)
                win.add_css_class("lock")
                child, keys = self.screen.build(primary=(i == 0), height=mon.get_geometry().height)
                win.set_child(child)
                win.add_controller(keys)
                self.lock.assign_window_to_monitor(win, mon)
        self.screen.tick()
        self.screen.update_status()
        GLib.timeout_add(30, self.screen.fade_in)
        GLib.timeout_add_seconds(10, self.screen.update_status)
        if self.screen.start_signin:
            GLib.timeout_add(300, lambda: self.screen.show_signin() and False)
        if PREVIEW and "typedemo" in sys.argv:  # typing: slow, fast, delete, wrong, right
            sc = self.screen
            sc.unlock = lambda: None
            entry = next(s["entry"] for s in sc.screens if s["entry"])
            plan, at = [], 700
            def typ(text, gap):
                nonlocal at
                for i in range(1, len(text) + 1):
                    plan.append((at, lambda t=text[:i]: entry.set_text(t)))
                    at += gap
            typ("hunter", 160)
            for i in range(5, 2, -1):
                plan.append((at, lambda i=i: entry.set_text("hunter"[:i]))); at += 120
            typ("hunqwertzuiopasdfghjklyxcvbnm123456789", 55)
            plan.append((at, lambda: sc.try_password(entry.get_text()))); at += 3200
            typ("meme", 110)
            plan.append((at, lambda: sc.try_password(entry.get_text())))
            for ms, fn in plan:
                GLib.timeout_add(ms, lambda f=fn: f() and False)
        if PREVIEW and "fpdemo" in sys.argv:    # ready, not recognized, recognized
            sc = self.screen
            sc.unlock = lambda: None
            for ms, fn in ((500, sc.fp_ready), (2600, lambda: sc.fp_touch(True)), (3600, sc.fp_fail),
                           (5600, lambda: sc.fp_touch(True)), (6600, sc.fp_match)):
                GLib.timeout_add(ms, lambda f=fn: f() and False)
        return False                            # (as a signal handler: run once)

    def preview_window(self, mon):
        win = Gtk.Window(application=self)
        LS.init_for_window(win)
        LS.set_namespace(win, "lockscreen-preview")
        LS.set_layer(win, LS.Layer.OVERLAY)
        for e in (LS.Edge.TOP, LS.Edge.BOTTOM, LS.Edge.LEFT, LS.Edge.RIGHT):
            LS.set_anchor(win, e, True)
        LS.set_exclusive_zone(win, -1)
        LS.set_keyboard_mode(win, LS.KeyboardMode.NONE)    # a preview must not take the keyboard
        win.add_css_class("lock")
        child, keys = self.screen.build(primary=True, height=mon.get_geometry().height)
        win.set_child(child)
        win.add_controller(keys)
        win.present()
        GLib.timeout_add(30, self.screen.fade_in)

    def finish(self):
        if getattr(self, "leaving", False):
            return                              # password and fingerprint at once
        self.leaving = True
        # fade out first (the desktop shows through), then unlock
        self.screen.fade_out()
        GLib.timeout_add(LEAVE_MS, self.unlock_now)

    def unlock_now(self):
        if self.lock:
            self.lock.unlock()
        if OWN_ACTIVE[0]:
            try:
                os.unlink(ACTIVE)
            except OSError:
                pass
            OWN_ACTIVE[0] = False
            locked_hint(False)
        self.unlocked = True
        if STANDBY:
            with open(RESULT, "w") as f:        # lock.sh can't see a standby's exit code
                f.write("unlocked")
        GLib.timeout_add(150, lambda: self.quit_with(0))
        return False

    def quit_with(self, code):
        self.exit_code = code
        self.release()
        self.quit()
        return False


def main():
    try:
        return run()
    finally:
        if OWN_ACTIVE[0]:
            try:
                os.unlink(ACTIVE)
            except OSError:
                pass


OWN_ACTIVE = [False]                    # this process made ACTIVE (it locked)


def locked_hint(on):
    """Tell logind the session is locked / unlocked, like GNOME and KDE do –
    programs that ask the system whether the screen is locked (e.g. a password
    manager set to lock "on system lock") see it. hypridle reports it as well
    (org.freedesktop.ScreenSaver, from Hyprland's lock notification)."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.call_sync("org.freedesktop.login1", "/org/freedesktop/login1/session/auto",
                      "org.freedesktop.login1.Session", "SetLockedHint",
                      GLib.Variant("(b)", (bool(on),)), None, Gio.DBusCallFlags.NONE, 2000, None)
    except GLib.Error as e:
        print("lockscreen: LockedHint:", e.message, file=sys.stderr, flush=True)


def run():
    if STANDBY:
        # only one lock screen may wait: a second one started right after the
        # first (before it wrote its pid file) stayed around forever
        import fcntl
        global STANDBY_LOCK
        STANDBY_LOCK = open(os.path.join(RUN, "lockscreen-standby.lock"), "w")
        try:
            fcntl.flock(STANDBY_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
    app = App()
    app.exit_code = 1
    app.run([])
    # only a real unlock ends with 0 – anything else makes lock.sh start hyprlock
    return app.exit_code if (PREVIEW or app.unlocked) else 1


if __name__ == "__main__":
    sys.exit(main())
